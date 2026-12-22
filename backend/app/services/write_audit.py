"""One audit record per write on a cluster resource, however the write ends.

`@audited_write(...)` wraps a route handler. The handler says what it learned through
`current_write()` (the owning project, the details, what a daemon failure really was), and the
record is written once, when the handler returns or raises: a refusal raised as an HTTPException
and a request cancelled while its worker ran are recorded like any other outcome.

The record names the organization that owns the target only when that is certain. On a cluster
several organizations share, a target nobody owns alone is recorded as ambiguous, so the task
journal does not fill in the cluster's first organization.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Dict, Optional, TypeVar

from fastapi import HTTPException

from app.core.error_sanitizer import sanitize_error
from app.core.lxd_errors import audit_error_code
from app.services.activity_logger import get_activity_logger
from app.services.instance_job_identity import resolve_instance_job_organization

logger = logging.getLogger(__name__)
T = TypeVar("T")

# A refused request may carry any text as a name.
_TARGET_ID_LIMIT = 512

CANCELLED = "CANCELLED"
CANCELLED_MESSAGE = "The request was cancelled; the change may still have been applied"


def failure_text(exc: BaseException) -> str:
    """The reason for the record. Addresses and paths are taken out; the log keeps the original."""
    if isinstance(exc, HTTPException):
        detail = exc.detail
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("code") or detail.get("error") or ""
        return sanitize_error(detail)
    return sanitize_error(str(exc)) or type(exc).__name__


class WriteAudit:
    """What the handler knows about its write so far."""

    def __init__(self, target_id: str = "", host: str = "", project: Optional[str] = None) -> None:
        self.target_id = target_id
        self.host = host
        self.project = project
        self.details: Dict[str, Any] = {}
        self._failure: Optional[BaseException] = None
        self._success = False

    def succeeded(self, **details: Any) -> None:
        self.details.update(details)
        self._success = True

    def failed(self, exc: BaseException) -> None:
        """The real failure, for a handler that answers with another exception."""
        self._failure = exc
        self._success = False

    def outcome(self, raised: Optional[BaseException]) -> Dict[str, Any]:
        """The record's result fields. A write that landed stays a success if answering it failed."""
        if self._success or (raised is None and self._failure is None):
            return {"result": "success"}
        failure = self._failure or raised
        if isinstance(failure, asyncio.CancelledError):
            return {"result": "failure", "error_code": CANCELLED, "error_message": CANCELLED_MESSAGE}
        assert failure is not None
        return {
            "result": "failure",
            "error_code": audit_error_code(failure),
            "error_message": failure_text(failure),
        }


_current: ContextVar[Optional[WriteAudit]] = ContextVar("write_audit", default=None)


def current_write() -> WriteAudit:
    """The write being served, or a throwaway one outside an audited handler."""
    return _current.get() or WriteAudit()


async def _organization(db: Any, host: str, project: Optional[str]) -> Dict[str, Any]:
    """The owning organization's fields; ambiguous when it is not certain or cannot be read."""
    try:
        owner = await resolve_instance_job_organization(db, cluster_id=host, project=project or "default")
    except Exception as exc:  # noqa: BLE001 - the write is done; its record must still go out
        logger.warning("Could not resolve the organization behind a write on %s: %s", host, type(exc).__name__)
        return {"target_organization_resolution": "ambiguous"}
    return {
        "target_organization_id": owner.organization_id,
        "target_organization_slug": owner.organization_slug,
        "target_organization_resolution": owner.resolution,
    }


def audited_write(
    action: str,
    target_type: str,
    *,
    target: str,
    host: str = "host",
    project: Optional[str] = None,
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """Record one `action` for each call of the decorated handler.

    `target`, `host` and `project` name the handler's parameters; `target` may reach into one
    ("request.name"). `project` is what the caller asked for: "default" is recorded when it was
    omitted, and the handler replaces it with the project that really owns the target.
    """

    def decorate(handler: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        signature = inspect.signature(handler)

        @functools.wraps(handler)
        async def run(*args: Any, **kwargs: Any) -> T:
            given = signature.bind(*args, **kwargs).arguments
            name: Any = given
            for part in target.split("."):
                name = name.get(part) if isinstance(name, dict) else getattr(name, part, None)
            audit = WriteAudit(
                target_id=str(name or "")[:_TARGET_ID_LIMIT],
                host=given.get(host) or "",
                project=(_text(given.get(project)) or "default") if project else None,
            )
            token = _current.set(audit)
            raised: Optional[BaseException] = None
            try:
                return await handler(*args, **kwargs)
            except BaseException as exc:
                raised = exc
                raise
            finally:
                _current.reset(token)
                await _record(audit, raised, given.get("db"))

        run.__audited_action__ = action  # type: ignore[attr-defined]
        return run

    async def _record(audit: WriteAudit, raised: Optional[BaseException], db: Any) -> None:
        # A cancelled request may belong to a stopping process: its record waits for nothing.
        organization: Dict[str, Any] = {"target_organization_resolution": "ambiguous"}
        try:
            if not isinstance(raised, asyncio.CancelledError):
                organization = await _organization(db, audit.host, audit.project)
        finally:
            get_activity_logger().log_activity(
                action=action,
                target_type=target_type,
                target_id=audit.target_id,
                target_host=audit.host,
                target_project=audit.project,
                details=audit.details or None,
                **organization,
                **audit.outcome(raised),
            )

    return decorate


def _text(value: Any) -> Optional[str]:
    """A parameter's value; a handler called directly carries FastAPI's Query object as default."""
    return value if isinstance(value, str) else None
