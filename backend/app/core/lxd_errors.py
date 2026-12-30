"""One mapper from an LXD daemon error onto an HTTP status.

The daemon answers a refused delete, a name clash and an unreachable socket with the same
kind of opaque string, and a router that catches `Exception` turns all three into 500. "The
volume is attached to an instance" is the operator's to fix; reported as a server fault, it
sends them to retry instead of detaching. The LXD routers share it so the mapping cannot drift.
"""

import logging
from typing import Optional, Tuple

import requests.exceptions as requests_exc
import urllib3.exceptions as urllib3_exc
from fastapi import HTTPException
from pylxd.exceptions import LXDAPIException
from sqlalchemy.exc import SQLAlchemyError
from urllib3.exceptions import MaxRetryError

from app.core.error_sanitizer import GENERIC_SERVER_ERROR, sanitize_error
from app.core.tenant_errors import cluster_refusal_text

logger = logging.getLogger(__name__)

# Matched against the lowercased message. The daemon's wording is not a stable API, so these
# stay broad; a miss costs a 400 with the real text, never a wrong success.
_NOT_FOUND = ("not found", "no such object")
_CONFLICT = ("already exists",)
# "is busy running a ..." is LXD refusing a second operation on an instance that already has
# one in flight: a conflict like an in-use volume, which the caller can retry once the first
# operation finishes.
# important: match "is used by", never the bare "used by". LXD's in-use refusals read
# "Network default is used by instance web-01", but "used by" also matches "The image used by
# this instance is incompatible with secureboot", a configuration problem a 409 misreports.
_IN_USE = ("in use", "is used by", "is busy", "busy running")
_UNREACHABLE = ("connect", "connection", "unreachable", "timed out", "timeout")


class OperationStillRunning(LXDAPIException):
    """The wait for an LXD operation ran out while the daemon was still working on it.

    important: not a refusal. The change may still be applied, so it is answered 504, as a read
    timeout is, and never as a failure the caller may simply repeat.
    """


STILL_RUNNING_DETAIL = "The cluster is still working on this change; check it again before retrying"


def lxd_http_error(exc: Exception, noun: str, name: str) -> HTTPException:
    """Map an LXD/daemon error onto a meaningful status instead of a blanket 500.

    `noun` and `name` only shape the 404 and 409 wording, ex; ("Image", fingerprint).
    """
    if isinstance(exc, OperationStillRunning):
        return HTTPException(status_code=504, detail=STILL_RUNNING_DETAIL)
    msg = str(exc)
    low = msg.lower()
    if any(t in low for t in _NOT_FOUND):
        return HTTPException(status_code=404, detail=f"{noun} '{name}' not found")
    if any(t in low for t in _CONFLICT):
        return HTTPException(status_code=409, detail=f"{noun} '{name}' already exists")
    if any(t in low for t in _UNREACHABLE):
        return HTTPException(status_code=503, detail="Could not reach the cluster")
    if any(t in low for t in _IN_USE):
        return HTTPException(status_code=409, detail=cluster_refusal_text(exc))
    # Remaining LXD errors are user-actionable validation failures.
    return HTTPException(status_code=400, detail=cluster_refusal_text(exc))


def read_timed_out(exc: BaseException) -> bool:
    """True when the peer accepted the connection and then stopped answering.

    important: `isinstance(exc, ReadTimeout)` never fires against this app's pooled clients.
    services/lxd/connection.py mounts `Retry(read=0)`, and urllib3 treats that 0 as a counter
    (util/retry.py increment): it decrements to -1, `is_exhausted()` sees a truthy negative,
    and the failure surfaces as MaxRetryError, which requests turns into a plain ConnectionError
    (adapters.py). `requests.exceptions.ReadTimeout` comes only from a session without a Retry,
    such as a caller's own, so both shapes are accepted.
    """
    if isinstance(exc, requests_exc.ReadTimeout):
        return True
    if isinstance(exc, requests_exc.ConnectTimeout):
        return False
    # The raw urllib3 shapes, when a caller drives urllib3 without requests.
    if isinstance(exc, urllib3_exc.ReadTimeoutError):
        return True
    if isinstance(exc, MaxRetryError):
        return isinstance(exc.reason, urllib3_exc.ReadTimeoutError)
    cause = exc.args[0] if getattr(exc, "args", None) else None
    if isinstance(cause, MaxRetryError):
        return isinstance(cause.reason, urllib3_exc.ReadTimeoutError)
    return False


def lxd_transport_error(exc: BaseException, host: str, action: str) -> HTTPException:
    """Map a transport failure onto the status that tells an operator what to do.

    504 when the host accepted the connection and then ran past the read budget: it is up but
    slow, which points at daemon or storage load. routers/images.py, routers/networks.py,
    routers/vms.py and routers/instances.py answer an upstream that did not finish the same
    way.

    503 for anything else: no usable connection, which is what `require_client` and the
    reachability breaker already mean. Merging the two would report a healthy cluster offline.

    The detail reaches the client: main.py replaces the body of a 500 with an opaque reference
    but keeps 502, 503 and 504 intact.
    """
    if read_timed_out(exc):
        return HTTPException(
            status_code=504,
            detail=f"{host} did not finish {action} in time",
        )
    # The exception text names the cluster's address and port (HTTPSConnectionPool(host=...)),
    # which a tenant reading a network list has no use for: it stays in the log.
    logger.warning("Could not reach %s while %s: %s", host, action, sanitize_error(str(exc)) if str(exc) else type(exc).__name__)
    return HTTPException(status_code=503, detail=f"Could not reach {host} while {action}")


def lxd_offload_error(exc: BaseException, host: str, action: str) -> HTTPException:
    """The answer for a daemon call that a bounded offload (core/blocking.py) did not finish.

    BlockingTimeout: the call ran past the caller's wall clock, so the host is up but slow, the
    same 504 as a read timeout. BlockingPoolFull: the call was shed before it started, a 503 the
    caller may retry. A write route adds its own "may still be applied" wording on top.
    """
    from app.core.blocking import BlockingPoolFull, BlockingTimeout

    if isinstance(exc, BlockingTimeout):
        return HTTPException(status_code=504, detail=f"{host} did not finish {action} in time")
    if isinstance(exc, BlockingPoolFull) or type(exc).__name__ == "ClusterConfigurationBusy":
        # The bound that shed it may be this cluster's or the whole pool's, so name neither.
        return HTTPException(
            status_code=503,
            detail=f"The dashboard is busy with other cluster operations; retry {action} on {host} shortly",
        )
    logger.error("unexpected offload failure for %s on %s: %r", action, host, exc)
    return HTTPException(status_code=500, detail=f"Could not finish {action}")


TRANSPORT_FAILURES = (
    requests_exc.ConnectionError,
    requests_exc.Timeout,
    urllib3_exc.MaxRetryError,
    urllib3_exc.NewConnectionError,
    urllib3_exc.ReadTimeoutError,
)

_REFUSAL_CODES = {
    400: "INVALID_REQUEST",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    412: "PreconditionFailed",
    428: "PRECONDITION_REQUIRED",
    503: "UNAVAILABLE",
    504: "LXD_TIMEOUT",
}


# Codes of a write that never reached the daemon.
REFUSED_BEFORE_SENDING = frozenset({"BUSY", "FORBIDDEN", "HTTP_422", "PRECONDITION_REQUIRED", "UNAVAILABLE"})


def audit_error_code(exc: BaseException) -> str:
    """One activity-log error code per kind of daemon failure, so an alert can match on it.

    LXD_TIMEOUT: the cluster was slow (a wall clock or a socket read ran out). BUSY: the call was
    shed before it started. UNREACHABLE: no usable connection. A refusal a route raised as an
    HTTPException is named by its status. Anything else keeps its type name.
    """
    from app.core.blocking import BlockingPoolFull, BlockingTimeout

    if isinstance(exc, BlockingPoolFull) or type(exc).__name__ == "ClusterConfigurationBusy":
        return "BUSY"
    if isinstance(exc, (BlockingTimeout, OperationStillRunning)) or read_timed_out(exc):
        return "LXD_TIMEOUT"
    if isinstance(exc, TRANSPORT_FAILURES) or type(exc).__name__ in (
        "LXDConnectionError",
        "ClientConnectionFailed",
    ):
        return "UNREACHABLE"
    if isinstance(exc, HTTPException):
        return _REFUSAL_CODES.get(exc.status_code, f"HTTP_{exc.status_code}")
    behind = _wrapped_transport_failure(exc)
    return audit_error_code(behind) if behind is not None else type(exc).__name__


def _wrapped_transport_failure(exc: BaseException) -> Optional[BaseException]:
    """The transport failure a service-layer error was raised from; a daemon's own answer has none."""
    if isinstance(exc, (LXDAPIException, HTTPException)):
        return None
    return transport_failure_behind(exc)


def log_lxd_failure(log: logging.Logger, what: str, exc: BaseException) -> None:
    """Log a failed cluster call at the level its cause deserves.

    A slow, busy or unreachable cluster and a daemon refusal are operational: WARNING, because
    the caller already gets a 4xx, 503 or 504 that says so. Anything else is a fault in this
    service: ERROR with the traceback.
    """
    if audit_error_code(exc) in ("LXD_TIMEOUT", "BUSY", "UNREACHABLE"):
        log.warning(f"{what} did not finish: {exc}")
    elif isinstance(exc, LXDAPIException):
        log.warning(f"{what} was refused by the cluster: {exc}")
    else:
        log.error(f"{what} failed: {exc}", exc_info=True)


def cluster_call_error(
    log: logging.Logger, exc: BaseException, *, host: str, action: str, noun: str, name: str
) -> HTTPException:
    """Log a failed cluster call once, at the level its cause deserves, and map it to its status.

    504 the cluster was slow, 503 it was busy or could not be reached, the daemon's own refusal by
    its meaning (404 only when it says the object is not there), and 500 with a fixed sentence for
    a fault of this service, whose text stays in the log. `action` reads as "deleting the volume".
    """
    log_lxd_failure(log, f"{action[:1].upper()}{action[1:]} {name} on {host}".replace("  ", " "), exc)
    if audit_error_code(exc) == "BUSY" or type(exc).__name__ == "BlockingTimeout":
        return lxd_offload_error(exc, host, action)
    if isinstance(exc, TRANSPORT_FAILURES):
        return lxd_transport_error(exc, host, action)
    if type(exc).__name__ in ("LXDConnectionError", "ClientConnectionFailed"):
        return HTTPException(status_code=503, detail=f"Could not reach {host} while {action}")
    if isinstance(exc, LXDAPIException):
        return lxd_http_error(exc, noun, name)
    behind = _wrapped_transport_failure(exc)
    if behind is not None:
        return lxd_transport_error(behind, host, action)
    return HTTPException(status_code=500, detail=GENERIC_SERVER_ERROR)


_DEFECTS = (TypeError, AttributeError, NameError, LookupError, AssertionError, SQLAlchemyError)


def first_behind(exc: BaseException, kinds: Tuple[type, ...]) -> Optional[BaseException]:
    """The first exception of one of `kinds` that `exc` is or was raised from, if any.

    Follows `__cause__`, then `__context__` unless the raiser suppressed it with `from None`,
    a few links deep.
    """
    seen = set()
    current: Optional[BaseException] = exc
    for _ in range(8):
        if current is None or id(current) in seen:
            return None
        seen.add(id(current))
        if isinstance(current, kinds):
            return current
        if isinstance(current, _DEFECTS):
            # A mistake made while an outage was being handled is not that outage.
            return None
        if current.__cause__ is not None:
            current = current.__cause__
        elif current.__suppress_context__:
            return None
        else:
            current = current.__context__
    return None


def transport_failure_behind(exc: BaseException) -> Optional[BaseException]:
    """The requests or urllib3 transport failure an exception was raised from, if any.

    A handler that turns every exception into its own still leaves the original failure on the
    chain, so the caller can be told the upstream was slow or unreachable.
    """
    return first_behind(exc, TRANSPORT_FAILURES)


def definitive_lxd_refusal(exc: LXDAPIException, phase: str) -> bool:
    """Whether LXD supplied a terminal verdict rather than a transport/wait ambiguity."""
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    if phase == "submitting" and isinstance(status_code, int) and 400 <= status_code < 500:
        return True
    try:
        metadata = response.json().get("metadata")
    except Exception:
        return False
    return isinstance(metadata, dict) and metadata.get("status") in {"Failure", "Cancelled"}
