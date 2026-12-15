"""Reading one allow-listed file from a guest, over the cluster's pinned REST session.

Uses LXD's file API (`GET /1.0/instances/<name>/files?path=`), not exec: nothing runs inside the
guest, so an app image without a shell (distroless) works, and Incus serves the same endpoint. The
daemon stats the path without following a final symlink and reports its type in `X-LXD-type` (LXD)
or `X-Incus-type` (Incus); only a regular file is read. The path is resolved inside the guest,
never on the host.

important: its own thread pool, never `exec_executor`. A guest decides how fast its file arrives,
and a guest owner can make that slow on purpose; on a shared pool that would stall every
integration's exec and file calls. Here the blast radius is other credential reads, each read has
a wall-clock deadline, and an instance that timed out is left alone for a while.

important: the bytes are secrets. They are never logged, never put in an exception message, and
travel only over a session held to the cluster's enrolled certificate: a cluster without a pin is
refused before anything is sent, as the Credentials panel does (services/guest_credentials/gates.py).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from fastapi import HTTPException
from pylxd.exceptions import LXDAPIException, NotFound

from app.core.blocking import BlockingPoolFull, BlockingTimeout, run_blocking
from app.core.lxd_path import safe_segment

logger = logging.getLogger(__name__)

# A credentials file is a few lines. Reading one byte past the cap tells "too large" from "exactly".
MAX_FILE_BYTES = 64 * 1024
# Per request: 3 s to connect, 10 s between bytes. A FIFO (the daemon blocks opening it) or a
# stalled agent ends here.
_SOCKET_TIMEOUT = (3, 10)
# The whole read, wall clock, checked between chunks: a guest that drips its file a byte at a time
# is cut here rather than holding a worker for as long as it likes. The last chunk can still take
# one socket timeout, so a read ends by _READ_DEADLINE + 10 s, inside _CALL_TIMEOUT.
_READ_DEADLINE = 15.0
_CHUNK = 4096
# Two sequential requests (the instance, then the file) at most.
_CALL_TIMEOUT = 28.0


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


_POOL_WORKERS = _env_int("ORCASTRA_INSTANCE_CREDENTIALS_POOL_WORKERS", 4)
_MAX_IN_FLIGHT = _env_int("ORCASTRA_INSTANCE_CREDENTIALS_MAX_IN_FLIGHT", 8)
# One cluster may hold at most this many reads at once, so a slow one cannot fill the pool.
_PER_CLUSTER = _env_int("ORCASTRA_INSTANCE_CREDENTIALS_MAX_PER_CLUSTER", 2)
_executor = ThreadPoolExecutor(max_workers=_POOL_WORKERS, thread_name_prefix="instance_credentials")

# After a read of an instance timed out, further reads of it are refused for this long. A FIFO at
# the path leaves the daemon blocked opening it each time, so polling it must not reach the guest.
COOLDOWN_SECONDS = 120
_COOLDOWN_CAP = 1024
_cooldowns: Dict[Tuple[str, str, str], float] = {}
_cooldown_lock = threading.Lock()

RUNNING = 103

ABSENT = "absent"
NOT_RUNNING = "not_running"
AGENT_UNAVAILABLE = "agent_unavailable"
PRESENT = "present"


@dataclass(frozen=True)
class GuestFile:
    state: str
    payload: bytes = b""
    instance_status: str = ""

    def __repr__(self) -> str:  # never print the payload, even in a traceback's locals
        return f"GuestFile(state={self.state!r}, size={len(self.payload)})"


class FileUnreadable(Exception):
    """The path exists but is not a file this feature reads. `reason` is a fixed code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def refusal(code: str, status_code: int, message: str, retry_after: Optional[int] = None) -> HTTPException:
    headers = {"Retry-After": str(retry_after)} if retry_after else None
    return HTTPException(status_code=status_code, detail={"code": code, "message": message}, headers=headers)


class GuestTooSlow(Exception):
    """The guest sent its file slower than the read deadline allows."""


def _unreachable(cluster_id: str) -> HTTPException:
    return refusal("cluster_unreachable", 503, f"Cluster '{cluster_id}' did not answer. Try again shortly.")


def _read_blocking(cluster_id: str, project: str, instance: str, path: str) -> GuestFile:
    from app.services.lxd_service import get_lxd_service
    from app.services.lxd_ws import connection_pin, lxd_client

    if lxd_client(cluster_id) is None:
        raise _unreachable(cluster_id)
    if not connection_pin(cluster_id):
        raise refusal(
            "cluster_not_pinned", 503,
            "This cluster's certificate could not be confirmed, so no credentials were read.",
        )
    scoped = get_lxd_service().connection_manager.get_project_client(cluster_id, project, timeout=_SOCKET_TIMEOUT)
    if scoped is None:
        raise _unreachable(cluster_id)

    api = scoped.api.instances[safe_segment(instance)]
    try:
        metadata = (api.get(timeout=_SOCKET_TIMEOUT).json() or {}).get("metadata") or {}
    except NotFound:
        raise refusal(
            "instance_not_found", 404, f"Instance '{instance}' does not exist in project '{project}'.",
        ) from None
    if int(metadata.get("status_code") or 0) != RUNNING:
        return GuestFile(NOT_RUNNING, instance_status=str(metadata.get("status") or "Unknown"))

    try:
        response = api.files.get(params={"path": path}, is_api=False, stream=True, timeout=_SOCKET_TIMEOUT)
    except NotFound:
        # The file, or a directory above it, is not there yet.
        return GuestFile(ABSENT)
    except LXDAPIException as exc:
        # LXD answers a VM whose agent is not up yet with an error naming the agent.
        message = str(exc).lower()
        if "agent" in message:
            return GuestFile(AGENT_UNAVAILABLE)
        # A FIFO, socket or device: LXD and Incus refuse it with 400 before opening it, and asking
        # again cannot change that, so it is the source's path to fix.
        if getattr(exc.response, "status_code", None) == 400 and "special file" in message:
            raise FileUnreadable("not_a_file") from None
        # Reported by status only: LXD's message may quote the path and the guest's error text.
        logger.warning(
            "Instance credentials read refused by %s for %s: status %s",
            cluster_id, instance, getattr(exc.response, "status_code", None),
        )
        raise refusal(
            "guest_read_failed", 502,
            "The cluster could not read the credentials file. Check the source's path, or try again.",
        ) from None

    headers = response.headers or {}
    # A missing type is refused, not assumed: the rule is "a regular file only", and a daemon that
    # does not say what it found has not said it is one.
    kind = headers.get("X-LXD-type") or headers.get("X-Incus-type")
    if kind != "file":
        response.close()
        raise FileUnreadable("symlink" if kind == "symlink" else "not_a_file")
    return GuestFile(PRESENT, _read_capped(response, MAX_FILE_BYTES, time.monotonic() + _READ_DEADLINE))


def _read_capped(response, limit: int, deadline: float) -> bytes:
    """The body, up to `limit` bytes and until `deadline`, as chunks arrive.

    `read1` returns what one socket read gave, so the deadline is checked at least every socket
    timeout; `iter_content` would wait for a whole chunk however slowly it trickles in.
    """
    chunks = []
    size = 0
    try:
        while True:
            chunk = response.raw.read1(_CHUNK, decode_content=True)
            if not chunk:
                return b"".join(chunks)
            size += len(chunk)
            if size > limit:
                raise FileUnreadable("too_large")
            chunks.append(chunk)
            if time.monotonic() > deadline:
                raise GuestTooSlow()
    finally:
        response.close()


def _cooling_down(key: Tuple[str, str, str]) -> int:
    """Seconds left on this instance's cooldown, or 0."""
    with _cooldown_lock:
        until = _cooldowns.get(key)
        if until is None:
            return 0
        left = until - time.monotonic()
        if left <= 0:
            _cooldowns.pop(key, None)
            return 0
        return int(left) + 1


def _start_cooldown(key: Tuple[str, str, str]) -> None:
    with _cooldown_lock:
        if len(_cooldowns) >= _COOLDOWN_CAP:
            now = time.monotonic()
            for stale in [k for k, until in _cooldowns.items() if until <= now]:
                _cooldowns.pop(stale, None)
            if len(_cooldowns) >= _COOLDOWN_CAP:
                _cooldowns.pop(next(iter(_cooldowns)))
        _cooldowns[key] = time.monotonic() + COOLDOWN_SECONDS


def _timed_out(key: Tuple[str, str, str]) -> HTTPException:
    _start_cooldown(key)
    return refusal(
        "guest_timeout", 504, "The guest did not send the file in time. Try again later.", COOLDOWN_SECONDS,
    )


async def read_guest_file(cluster_id: str, project: str, instance: str, path: str) -> GuestFile:
    """The file at `path` in the instance, or why it cannot be read yet.

    Raises FileUnreadable for a path that is not a regular file of at most 64 KiB, and an
    HTTPException (404 instance, 503 cluster or cooldown, 504 slow guest) for the rest.
    """
    key = (cluster_id, project, instance)
    left = _cooling_down(key)
    if left:
        raise refusal(
            "guest_cooling_down", 503,
            "This instance did not send the file in time a moment ago. Try again later.", left,
        )
    try:
        return await run_blocking(
            _read_blocking, cluster_id, project, instance, path,
            timeout=_CALL_TIMEOUT, label=f"instance credentials read {instance}@{cluster_id}",
            executor=_executor, max_in_flight=_MAX_IN_FLIGHT,
            concurrency_key=cluster_id, max_in_flight_per_key=_PER_CLUSTER,
        )
    except (HTTPException, FileUnreadable):
        raise
    except BlockingPoolFull:
        raise refusal("busy", 503, "Too many credential reads are running. Try again shortly.", 5) from None
    except (BlockingTimeout, GuestTooSlow):
        raise _timed_out(key) from None
    except Exception as exc:  # noqa: BLE001 - reported by type only; LXD's text may echo a path
        status: Optional[int] = getattr(getattr(exc, "response", None), "status_code", None)
        logger.warning(
            "Instance credentials read failed on %s/%s: %s (status %s)",
            cluster_id, instance, type(exc).__name__, status,
        )
        if "timeout" in type(exc).__name__.lower():
            raise _timed_out(key) from None
        raise _unreachable(cluster_id) from None
