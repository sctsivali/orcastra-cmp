"""One audit record per raw-proxy call, on every way out of the handler.

The handler writes its own record where it knows most (LXD's answer, a named gate, a timeout).
`one_record_per_call` covers the exits that wrote none: a refusal raised as an HTTPException (no
grant, a fence, the breaker, a full pool, a cluster that could not be reached) and a request
cancelled while it was being served, which no `except Exception` sees.
"""

from __future__ import annotations

import asyncio
import functools
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple, TypeVar

from fastapi import HTTPException

from app.services.key_party_bound import is_party_bounded

T = TypeVar("T")

_REFUSED_BY_STATUS = {
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    429: "rate_limited",
    503: "unavailable",
}


class RawProxyCall:
    """What one raw-proxy call has done so far."""

    def __init__(self) -> None:
        self.recorded = False
        # The request left for the daemon and its answer is not in: a write may still land.
        self.in_flight_write = False


_current: ContextVar[Optional[RawProxyCall]] = ContextVar("raw_proxy_call", default=None)


def current_call() -> RawProxyCall:
    """The call being served, or a throwaway one outside a request."""
    return _current.get() or RawProxyCall()


def mark_recorded() -> None:
    current_call().recorded = True


def refusal_code(refusal: HTTPException) -> str:
    """A fixed reason for a refusal: its own code when it carries one, else one by status."""
    detail = refusal.detail
    code = (detail.get("code") or detail.get("error")) if isinstance(detail, dict) else None
    if isinstance(code, str) and code:
        return code
    return _REFUSED_BY_STATUS.get(refusal.status_code, f"http_{refusal.status_code}")


def granted_target(
    api_key: Dict[str, Any],
    cluster_id: Optional[str],
    project: Optional[str],
    *,
    failed: bool,
    view_only: bool = False,
) -> Tuple[Optional[str], Optional[str], Dict[str, Any]]:
    """The cluster and project a key's record names, and extra details.

    important: the journal shows a row to whoever holds its cluster and project. A key without a
    grant there would write its own text into another tenant's log, and so would a failed call on
    the `default` a key shares with another party (`view_only` when a gate just said so). Such a
    record names no target and carries what was asked for as details.
    """
    if cluster_id is None or not failed:
        return cluster_id, project, {}
    named = (project or "default").strip() or "default"
    shared = named == "default" and (view_only or is_party_bounded(api_key, cluster_id))
    for grant in api_key.get("cluster_permissions") or []:
        if grant.get("cluster_id") == cluster_id and not shared:
            allowed = grant.get("projects", ["default"])
            # A cluster-wide call names no project.
            if project is None or "*" in allowed or named in allowed:
                return cluster_id, project, {}
    return None, None, {"requested_cluster": cluster_id[:255], "requested_project": named[:255]}


def one_record_per_call(
    *,
    refused: Callable[[Any, Any, HTTPException, str], None],
    cancelled: Callable[[Any, Any, bool], None],
) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    """Decorate the raw-proxy handler so that an exit without a record gets one.

    `refused(api_key, request, refusal, code)` and `cancelled(api_key, request, may_have_landed)`
    write it. A request refused with 400 is malformed (a path or a name that addresses nothing, an
    unknown method): it reached no cluster and names no resource, so it is not recorded.
    """

    def decorate(handler: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @functools.wraps(handler)
        async def run(*args: Any, **kwargs: Any) -> T:
            request, api_key = kwargs["request"], kwargs["api_key"]
            call = RawProxyCall()
            token = _current.set(call)
            try:
                return await handler(*args, **kwargs)
            except HTTPException as refusal:
                if not call.recorded and refusal.status_code != 400:
                    refused(api_key, request, refusal, refusal_code(refusal))
                raise
            except asyncio.CancelledError:
                if not call.recorded:
                    cancelled(api_key, request, call.in_flight_write)
                raise
            finally:
                _current.reset(token)

        return run

    return decorate
