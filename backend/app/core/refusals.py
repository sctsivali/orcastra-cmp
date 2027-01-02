"""What a cluster or the database refused, when the route did not say so itself.

A route that lets such an error through, or wraps it into a 500, blames this service for the
caller's own value, for two people doing the same thing at once, or for an answer the cluster gave.
Only what can be told apart for certain is named; anything else stays the fault it was.
"""

from __future__ import annotations

from typing import Optional

from fastapi import HTTPException
from pylxd.exceptions import LXDAPIException
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm.exc import StaleDataError

from app.core.lxd_errors import first_behind, lxd_http_error
from app.core.tenant_errors import TENANT_SENTENCES, cluster_refusal_text

KINDS = (LXDAPIException, DBAPIError, StaleDataError)

_SAVED_MEANWHILE = "This was already saved, or somebody else saved it just now. Reload and check before trying again."
_GONE_MEANWHILE = "Somebody else changed or removed this just now. Reload and try again."
_UNKNOWN_REFERENCE = "This request names something that does not exist any more, or that is still in use."
_FAILED_THERE = "The cluster could not do this because of an error of its own."
_NOT_ALLOWED_THERE = "The cluster does not allow the dashboard to do this."
_BAD_VALUE = "A value in this request is too long, too large, or holds a character that cannot be stored."

# SQLSTATE. A missing value (23502) or a broken check is this service's own mistake and is not here.
_UNIQUE, _FOREIGN_KEY = "23505", "23503"
_VALUE = frozenset({"22001", "22003", "22021", "22P05"})


def _database_refusal(exc: DBAPIError) -> Optional[HTTPException]:
    state = getattr(exc.orig, "sqlstate", None)
    if state == _UNIQUE:
        return HTTPException(status_code=409, detail=_SAVED_MEANWHILE)
    if state == _FOREIGN_KEY:
        return HTTPException(status_code=409, detail=_UNKNOWN_REFERENCE)
    # asyncpg refuses a number the column cannot hold before it is sent, under the general code.
    if state in _VALUE or (state == "22000" and "out of int" in str(exc.orig)):
        return HTTPException(status_code=422, detail=_BAD_VALUE)
    return None


def _cluster_fault(exc: LXDAPIException) -> Optional[HTTPException]:
    """The daemon's own failure, which is neither this service's nor the caller's."""
    status = int(getattr(getattr(exc, "response", None), "status_code", 0) or 0)
    if status != 403 and status < 500:
        return None
    said = cluster_refusal_text(exc, limit=240)
    # A Tenant reads a sentence of ours that stands on its own, or that nothing is known.
    if said in TENANT_SENTENCES:
        detail = said
    elif status == 403:
        bare = said.strip(" .").lower() in ("", "forbidden", "not authorized", "certificate is restricted")
        detail = f"{_NOT_ALLOWED_THERE} " + ("Its certificate may be restricted there." if bare else f"It answered: {said}")
    else:
        detail = f"{_FAILED_THERE} It answered: {said}" if said else _FAILED_THERE
    if status == 503:
        return HTTPException(status_code=503, detail=detail, headers={"Retry-After": "5"})
    return HTTPException(status_code=502, detail=detail)


def refusal_behind(exc: BaseException) -> Optional[HTTPException]:
    """The refusal on the exception chain as the answer it is, or None. No I/O."""
    found = first_behind(exc, KINDS)
    if isinstance(found, StaleDataError):
        return HTTPException(status_code=409, detail=_GONE_MEANWHILE)
    if isinstance(found, DBAPIError):
        return _database_refusal(found)
    if isinstance(found, LXDAPIException):
        answer = lxd_http_error(found, "Resource", "")
        if answer.status_code == 404:
            return HTTPException(status_code=404, detail="The cluster has no such resource. It may have been removed just now.")
        if answer.status_code == 409 and "already exists" in str(answer.detail):
            return HTTPException(status_code=409, detail="The cluster already has a resource with this name.")
        # 400 is what an answer no text explains falls back to, so the daemon's own status decides it.
        return (_cluster_fault(found) if answer.status_code == 400 else None) or answer
    return None
