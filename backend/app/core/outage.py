"""The outage behind an exception a route could not name.

Many routes turn every exception into a 500, and a call without its own handler raises straight
through. When a slow or unreachable cluster, a full worker pool or an unreadable Vault is on the
exception chain, that is what the caller is told; only a fault of this service stays a 500.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from pylxd.exceptions import ClientConnectionFailed

from app.core import vault_token
from app.core.blocking import BlockingPoolFull, BlockingTimeout
from app.core.error_sanitizer import cluster_error_text
from app.core.lxd_errors import TRANSPORT_FAILURES, first_behind, read_timed_out
from app.core.registry_guard import vault_unavailable_error
from app.core.vault_client import VaultClientError
from app.services.lxd.exceptions import LXDConnectionError, LXDLocalStorageError

_KINDS = (
    BlockingTimeout, BlockingPoolFull, VaultClientError, LXDLocalStorageError, LXDConnectionError,
    ClientConnectionFailed, *TRANSPORT_FAILURES,
)
_SLOW = "A cluster or service this request needs did not answer in time."
_UNREACHED = "A cluster or service this request needs could not be reached. Try again shortly."
_BUSY = "The dashboard is busy with other cluster operations. Try again in a few seconds."
_RETRY = "Try again shortly."
# A write may still land after its wall, so repeating it blindly could do it twice.
_CHECK_FIRST = "The change may still finish. Check its result before trying again."


@dataclass(frozen=True)
class Outage:
    status_code: int
    detail: Any
    cause: BaseException
    headers: Dict[str, str] = field(default_factory=dict)


def cause_of(exc: BaseException) -> Optional[BaseException]:
    """The first known outage on the chain, or None. No I/O.

    The first match decides: a Vault failure raised from a refused socket is Vault's.
    """
    return first_behind(exc, _KINDS)


def outage_from(cause: BaseException, *, changes_something: bool) -> Optional[Outage]:
    """What to answer for a cause `cause_of` found. None when it is a fault after all.

    Blocking for a Vault refusal: telling a refused token from a missing policy asks Vault.
    """
    if isinstance(cause, BlockingTimeout) or read_timed_out(cause):
        return Outage(504, f"{_SLOW} {_CHECK_FIRST if changes_something else _RETRY}", cause)
    if isinstance(cause, BlockingPoolFull):
        return Outage(503, _BUSY, cause, {"Retry-After": "5"})
    if isinstance(cause, VaultClientError):
        # A document that is not there, or a path the client refused, is not an outage.
        if not vault_token.store_failed(cause, vault_only=True):
            return None
        shared = vault_unavailable_error()
        return Outage(shared.status_code, shared.detail, cause, dict(shared.headers or {}))
    if isinstance(cause, LXDConnectionError) and str(cause):
        return Outage(503, cluster_error_text(cause), cause)
    return Outage(503, _UNREACHED, cause)
