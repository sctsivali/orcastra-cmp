"""After a credentials read of an instance timed out, further reads of it rest for a while.

A FIFO at the path leaves the daemon blocked opening it, and a guest can send its file as slowly as
it likes, so polling such an instance must not reach the guest again for COOLDOWN_SECONDS.

important: the rest is kept in the shared store, so it holds on every backend worker. Each worker
also keeps its own copy, which is what applies while the store cannot answer: a Redis outage
loosens the rule to one read per worker, never to none. The key is a digest of the target, so the
store never names a customer's instance.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

COOLDOWN_SECONDS = 120
LOCAL_CAP = 1024
_KEY_PREFIX = "orcastra:instance_credentials:cooldown:"

_local: Dict[str, float] = {}
_lock = threading.Lock()


def _shared_store() -> Optional[Any]:
    from app.core.cache import get_cache_manager

    return get_cache_manager().redis_client


def _digest(cluster_id: str, project: str, instance: str) -> str:
    return hashlib.sha256("\0".join((cluster_id, project, instance)).encode("utf-8")).hexdigest()


def _local_left(digest: str) -> int:
    with _lock:
        until = _local.get(digest)
        if until is None:
            return 0
        left = until - time.monotonic()
        if left <= 0:
            _local.pop(digest, None)
            return 0
        return int(left) + 1


def _local_start(digest: str) -> None:
    with _lock:
        if len(_local) >= LOCAL_CAP:
            now = time.monotonic()
            for stale in [k for k, until in _local.items() if until <= now]:
                _local.pop(stale, None)
            if len(_local) >= LOCAL_CAP:
                _local.pop(next(iter(_local)))
        _local[digest] = time.monotonic() + COOLDOWN_SECONDS


def _shared_left(digest: str) -> int:
    store = _shared_store()
    if store is None:
        return 0
    key = _KEY_PREFIX + digest
    try:
        ttl = int(store.ttl(key))
        if ttl == -1:
            # A SET whose expiry was lost would rest the guest for good; give it one.
            store.expire(key, COOLDOWN_SECONDS)
            return COOLDOWN_SECONDS
        return max(ttl, 0)
    except Exception as exc:  # noqa: BLE001 - the worker's own copy still applies
        logger.debug("Instance credentials cooldown not readable from the shared store: %s", type(exc).__name__)
        return 0


def seconds_left(cluster_id: str, project: str, instance: str) -> int:
    """Seconds this instance still rests, or 0 when it may be read."""
    digest = _digest(cluster_id, project, instance)
    return max(_local_left(digest), _shared_left(digest))


def start(cluster_id: str, project: str, instance: str) -> None:
    """Rest this instance for COOLDOWN_SECONDS, on every worker the shared store reaches."""
    digest = _digest(cluster_id, project, instance)
    _local_start(digest)
    store = _shared_store()
    if store is None:
        return
    try:
        store.set(_KEY_PREFIX + digest, "1", ex=COOLDOWN_SECONDS)
    except Exception as exc:  # noqa: BLE001 - this worker rests it regardless
        logger.warning("Instance credentials cooldown kept on this worker only: %s", type(exc).__name__)


def forget_local() -> None:
    """Drop this process's copy. For tests, which stand in for another worker with it."""
    with _lock:
        _local.clear()


def local_size() -> int:
    with _lock:
        return len(_local)
