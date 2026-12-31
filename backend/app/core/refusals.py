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

KINDS = (LXDAPIException, DBAPIError, StaleDataError)

_SAVED_MEANWHILE = "This was already saved, or somebody else saved it just now. Reload and check before trying again."
_GONE_MEANWHILE = "Somebody else changed or removed this just now. Reload and try again."
_UNKNOWN_REFERENCE = "This request names something that does not exist any more, or that is still in use."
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
        return answer
    return None
