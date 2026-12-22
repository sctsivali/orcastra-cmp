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
from pylxd.exceptions import LXDAPIException

from app.core.error_sanitizer import sanitize_error
from app.core.lxd_errors import audit_error_code
from app.core.org_scope import default_is_view_only, get_current_allowed_clusters, project_is_visible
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
        # What the caller named. `project` may be replaced by the owner, which it may not see.
        self.asked_project = project
        self.details: Dict[str, Any] = {}
        self._failure: Optional[BaseException] = None
        self._success = False
        self._hidden = False

    def succeeded(self, **details: Any) -> None:
        self.details.update(details)
        self._success = True

    def failed(self, exc: BaseException) -> None:
        """The real failure, for a handler that answers with another exception."""
        self._failure = exc

    def hide_target(self) -> None:
        """The target turned out to be another party's: the record must not name or reach it."""
        self._hidden = True

    def refused(self, raised: Optional[BaseException]) -> bool:
        """Whether this service turned the request away before anything was sent to the cluster."""
        return (
            isinstance(raised, HTTPException)
            and (raised.status_code < 500 or raised.status_code == 503)
            and not self._success
            and self._failure is None
            and not _came_from_the_cluster(raised)
        )

    @property
    def landed(self) -> bool:
        return self._success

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


def _came_from_the_cluster(raised: BaseException) -> bool:
    """Whether a daemon answer, a lost connection or a wall clock is behind an HTTPException."""
    current: Optional[BaseException] = raised
    for _ in range(8):
        current = (current.__cause__ or current.__context__) if current is not None else None
        if current is None:
            return False
        if isinstance(current, LXDAPIException) or audit_error_code(current) in ("LXD_TIMEOUT", "UNREACHABLE"):
            return True
    return False


def read_back(read: Callable[[], T]) -> T:
    """Read what was just written. The write landed, so its record stays a success if this fails."""
    try:
        return read()
    except Exception:
        current_write().succeeded()
        raise


def _in_reach(host: str, project: Optional[str]) -> bool:
    """Whether the caller may see this cluster and project at all."""
    allowed = get_current_allowed_clusters()
    if allowed is not None and host not in allowed:
        return False
    # A cluster-wide write (a group, the server configuration) names no project.
    return project is None or project_is_visible(host, project)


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
        where = {"target_host": audit.host, "target_project": audit.project}
        details = dict(audit.details)
        # important: the journal shows a row to whoever holds its cluster and project, and one
        # without a project to every party on the cluster. A write refused for want of access would
        # put this caller's text in another tenant's log, so its record names no target; what was
        # asked for is a detail.
        refused = audit.refused(raised)
        if refused:
            details.setdefault("refused", audit_error_code(raised).lower())
        outside = (
            audit._hidden
            or (refused and raised.status_code == 403)
            # Nothing this caller sends there can land, and a missing project reads as `default`.
            or (not audit.landed and default_is_view_only(audit.host, audit.project))
            or not _in_reach(audit.host, audit.project)
        )
        if outside:
            where = {"target_host": None, "target_project": None}
            details.update(requested_host=audit.host[:255], requested_project=(audit.asked_project or "")[:255])
        try:
            if not outside and not isinstance(raised, asyncio.CancelledError):
                organization = await _organization(db, audit.host, audit.project)
        finally:
            get_activity_logger().log_activity(
                action=action,
                target_type=target_type,
                target_id=audit.target_id,
                details=details or None,
                **where,
                **organization,
                **audit.outcome(raised),
            )

    return decorate


def _text(value: Any) -> Optional[str]:
    """A parameter's value; a handler called directly carries FastAPI's Query object as default."""
    return value if isinstance(value, str) else None
