"""Stale-while-revalidate for the fan-out response caches.

A fan-out list body is cached per scope. Past its soft TTL an entry is still served at once for up
to SWR_MAX_STALE_SECONDS (RFC 5861) while one background read replaces it. A mutation still
invalidates at once (generation fences and key sweeps in core/cache.py), and a background read that
started before an invalidation never writes back. RequestIdMiddleware reports X-Orcastra-Cache
(hit | stale | miss | bypass) and X-Orcastra-Cache-Age; `fresh=true` always reads the clusters.

important: the key is always built here from the request's scope (get_scope_cache_key) and the
background read runs in a copy of the request's context, so it sees the same cluster set, tenant
ACL and project bound. A builder must not capture the request's database session or Request
object: the background read may outlive the request.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from dataclasses import dataclass
from time import monotonic
from typing import Any, Awaitable, Callable, Dict, Optional

from app.core.cache_envelope import Entry, unwrap, wrap
from app.core.org_scope import get_scope_cache_key
from app.core.request_context import get_request_context
from app.core.single_flight import is_rebuilding, rebuild_lock, release_lock, run_collapsed
from app.services.collector_leadership import CollectorLease

logger = logging.getLogger(__name__)

NAMESPACE = "api_responses"
# How long past its soft TTL an entry may still be served while a background read replaces it.
SWR_MAX_STALE_SECONDS = 180
# The same limit for lists that describe configuration (networks, pools, images), for a caller that
# asked for it with `Cache-Control: max-stale`. The console's pages do: they show the age and ask
# again until the background read lands. An API client that reads once never gets the longer window.
CONFIG_MAX_STALE_SECONDS = 3600
# One background read per key across every worker. Released after a write; left to lapse after a
# failed read, which spaces out retries against a fleet that is not answering.
REFRESH_LEASE_SECONDS = 60
MAX_BACKGROUND_REFRESHES = 8

HIT, STALE, MISS, BYPASS = "hit", "stale", "miss", "bypass"

_refreshing: Dict[str, asyncio.Task] = {}
_in_background: contextvars.ContextVar[bool] = contextvars.ContextVar("swr_background", default=False)
# What the build running in this context would store, so a read that finishes after the answer
# went out (fanout.gather_clusters) can ask for one background read to put it in.
_building: contextvars.ContextVar[Optional[tuple]] = contextvars.ContextVar("swr_building", default=None)
# True while a forced refresh (fresh=true) builds: nothing below it may answer from a cache.
_forced: contextvars.ContextVar[bool] = contextvars.ContextVar("swr_forced", default=False)


@dataclass(frozen=True)
class Built:
    """What one read of the clusters produced.

    `value` is returned to the caller that built it (usually the response model); `body` is the
    JSON-ready form that is cached. `fresh_for` is the soft TTL, or None when the handler's own
    rule says this answer must not be cached (ex; no cluster answered, or the read was partial).
    `max_stale` is how long past `fresh_for` a caller that opted in may still be served this body;
    leave it out of an answer that is still waiting on a cluster (late_nodes).
    """

    value: Any
    body: Any
    fresh_for: Optional[int]
    max_stale: Optional[int] = None


@dataclass(frozen=True)
class Served:
    state: str
    value: Any = None
    body: Any = None
    age: Optional[float] = None

    @property
    def built(self) -> bool:
        return self.state in (MISS, BYPASS)

    def as_model(self, model: Callable[..., Any]) -> Any:
        """The response model: the one built in this request, or one parsed from the cache."""
        if self.built:
            return self.value
        return model(**self.body)


async def serve(
    *,
    cache: Optional[Any],
    base_key: str,
    fresh: bool,
    build: Callable[[], Awaitable[Built]],
    generation: Optional[Callable[[], Any]] = None,
    label: str,
    kind: Optional[str] = None,
) -> Served:
    """Answer from the cache when it can, read the clusters when it must.

    `generation` returns the token(s) a mutation advances; a read during which it changed is not
    written back. Call this after the handler's own access checks: it is not an authorization
    boundary, only a cache.

    `kind` is the family CacheManager.supersede() names; the key's first segment by default. An
    entry read before its family was superseded is only good for a caller that sent
    `Cache-Control: max-stale`; anyone else waits for a fresh read.
    """
    if cache is None:
        # No cache configured, which some handlers tolerate: read, never remember.
        built = await build()
        return _record(Served(BYPASS if fresh else MISS, value=built.value, body=built.body, age=0.0))

    key = get_scope_cache_key(base_key)
    if ":scope=" not in key:
        raise RuntimeError(f"refusing to cache {label} under an unscoped key")

    family = kind or base_key.partition(":")[0]

    if not fresh:
        entry, authoritative = _read(cache, key)
        if entry is not None:
            now = time.time()
            superseded = _superseded(cache, family, entry)
            if entry.is_fresh(now) and not superseded:
                return _record(Served(HIT, body=entry.value, age=entry.age(now)))
            if authoritative and _within_stale_window(entry, now, _accepted_staleness(), superseded):
                _schedule_refresh(cache, key, base_key, build, generation, label)
                return _record(Served(STALE, body=entry.value, age=entry.age(now)))

    # The clock single_flight marks rebuilds with; entry ages use wall time (time.time).
    arrived_at = monotonic()

    async def rebuild() -> Served:
        forced = _forced.set(fresh)
        try:
            built = await _build_and_store(cache, key, base_key, build, generation, label)
        finally:
            _forced.reset(forced)
        return Served(BYPASS if fresh else MISS, value=built.value, body=built.body, age=0.0)

    def reread() -> Optional[Served]:
        entry, _ = _read(cache, key)
        now = time.time()
        if entry is None or not entry.is_fresh(now) or _superseded(cache, family, entry):
            return None
        return Served(HIT, body=entry.value, age=entry.age(now))

    served = await run_collapsed(
        key, forced=fresh, arrived_at=arrived_at, rebuild=rebuild, reread=reread
    )
    return _record(served)


def _read(cache: Any, key: str) -> tuple[Optional[Entry], bool]:
    getter = getattr(cache, "get_entry", None)
    if getter is not None:
        result = getter(NAMESPACE, key)
        # A catch-all cache double answers None here instead of a pair.
        raw, authoritative = result if isinstance(result, tuple) else (result, True)
    else:
        # A cache double without get_entry: its get() hands back whatever was set.
        raw, authoritative = cache.get(NAMESPACE, key), True
    if raw is None:
        return None, authoritative
    return unwrap(raw), authoritative


def _accepted_staleness() -> int:
    """Seconds of staleness this request accepts (`Cache-Control: max-stale=N`), 0 when it said none."""
    context = get_request_context()
    return int(context.extra.get("max_stale_s") or 0) if context is not None else 0


def _superseded(cache: Any, family: str, entry: Entry) -> bool:
    """Whether a change outside the console was reported after this entry's read began."""
    marked_at = getattr(cache, "superseded_at", None)
    if not callable(marked_at) or entry.build_started_at is None:
        return False
    at = marked_at(family)
    return isinstance(at, float) and entry.build_started_at <= at


def _within_stale_window(entry: Entry, now: float, accepted: int = 0, superseded: bool = False) -> bool:
    if entry.stored_at is None or entry.fresh_for is None:
        return False
    if superseded and accepted <= 0:
        return False
    window = SWR_MAX_STALE_SECONDS
    if entry.max_stale is not None:
        window = max(window, min(entry.max_stale, accepted))
    return now - entry.stored_at <= entry.fresh_for + window


async def _build_and_store(
    cache: Any,
    key: str,
    base_key: str,
    build: Callable[[], Awaitable[Built]],
    generation: Optional[Callable[[], Any]],
    label: str,
) -> Built:
    started = time.time()
    before = generation() if generation is not None else None
    token = _building.set((cache, key, base_key, build, generation, label))
    try:
        built = await build()
    finally:
        _building.reset(token)
    if built.fresh_for is None:
        _end_long_window(cache, key, base_key.partition(":")[0], started, generation, before)
        return built
    if get_scope_cache_key(base_key) != key:
        # The scope this read computed with is not the one its key names. Never write it.
        logger.error("Not caching %s: the scope changed during the read", label)
        return built
    if generation is not None and generation() != before:
        logger.info("Not caching %s: a mutation completed during the read", label)
        return built
    current, _ = _read(cache, key)
    if current is not None and (current.build_started_at or 0.0) > started:
        # A read that started later (an operator's forced refresh) has already written.
        return built
    cache.set(
        NAMESPACE,
        key,
        wrap(
            built.body, stored_at=time.time(), build_started_at=started,
            fresh_for=built.fresh_for, max_stale=built.max_stale,
        ),
        ttl=built.fresh_for + max(SWR_MAX_STALE_SECONDS, built.max_stale or 0),
    )
    # important: the check above and this write are separate Redis calls. An invalidation that
    # advanced the generation and swept the key between them would leave this pre-mutation body in
    # place for the whole stale window, so check again after the write and drop the key; the worst
    # case is one extra miss.
    if generation is not None and generation() != before:
        logger.info("Dropping %s: a mutation completed while it was being written", label)
        delete = getattr(cache, "delete", None)
        if delete is not None:
            delete(NAMESPACE, key)
    return built


def _end_long_window(
    cache: Any, key: str, family: str, started: float, generation: Optional[Callable[[], Any]], before: Any
) -> None:
    """Stop showing an old list for the rest of its hour once a newer read could not be kept.

    A cluster now refuses, or answered in part, so the answer is not cached. The entry falls back to
    the default window; one known to predate a change goes at once.
    """
    entry, _ = _read(cache, key)
    delete = getattr(cache, "delete", None)
    if entry is None or delete is None or (entry.build_started_at or 0.0) > started:
        return
    if _superseded(cache, family, entry):
        delete(NAMESPACE, key)
        return
    if entry.max_stale is None or entry.stored_at is None or entry.fresh_for is None:
        return
    left = int(entry.stored_at + entry.fresh_for + SWR_MAX_STALE_SECONDS - time.time())
    if left <= 0:
        delete(NAMESPACE, key)
        return
    cache.set(
        NAMESPACE,
        key,
        wrap(
            entry.value, stored_at=entry.stored_at, build_started_at=entry.build_started_at or 0.0,
            fresh_for=entry.fresh_for,
        ),
        ttl=left,
    )
    # A mutation that swept the key between the read and the write above must win.
    if generation is not None and generation() != before:
        delete(NAMESPACE, key)


def _schedule_refresh(
    cache: Any,
    key: str,
    base_key: str,
    build: Callable[[], Awaitable[Built]],
    generation: Optional[Callable[[], Any]],
    label: str,
) -> None:
    if key in _refreshing or is_rebuilding(key):
        return
    if len(_refreshing) >= MAX_BACKGROUND_REFRESHES:
        logger.debug("Not refreshing %s in the background: %d already running", label, len(_refreshing))
        return
    lease = CollectorLease(
        f"orcastra:swr_lease:{NAMESPACE}:{key}",
        REFRESH_LEASE_SECONDS,
        lambda: getattr(cache, "redis_client", None),
    )
    if not lease.claim():
        return
    context = contextvars.copy_context()
    context.run(_in_background.set, True)
    task = asyncio.get_running_loop().create_task(
        _refresh(cache, key, base_key, build, generation, label, lease),
        name=f"swr:{label}",
        context=context,
    )
    _refreshing[key] = task
    task.add_done_callback(lambda done: _forget(key, done))


async def _refresh(
    cache: Any,
    key: str,
    base_key: str,
    build: Callable[[], Awaitable[Built]],
    generation: Optional[Callable[[], Any]],
    label: str,
    lease: CollectorLease,
) -> None:
    started = monotonic()
    wrote = False
    # important: take the per-key rebuild lock a miss or a forced refresh takes. Two reads of one
    # list side by side in this worker meet in the bounded per-cluster pools, and the second is
    # refused with a 503. A forced refresh queued behind this read then reads the clusters itself,
    # because a background read never marks a rebuild.
    lock = rebuild_lock(key)
    try:
        async with lock:
            built = await _build_and_store(cache, key, base_key, build, generation, label)
        wrote = built.fresh_for is not None
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - a failed background read keeps the stale entry
        logger.warning("Background refresh of %s failed: %s: %s", label, type(exc).__name__, exc)
    finally:
        release_lock(key)
        logger.info(
            "swr refresh %s %d ms wrote=%s", label, round((monotonic() - started) * 1000), wrote
        )
    if wrote:
        lease.release()


def building_forced() -> bool:
    """Whether the build running in this context is a forced refresh (fresh=true)."""
    return _forced.get()


def capture_refresh() -> Optional[Callable[[], None]]:
    """A call that schedules one background read of the entry the current build would store.

    None outside a build. For a cluster read that outlived its wall: when it finishes, its result
    stands in for that cluster (fanout.gather_clusters), and this rebuild puts it into the body
    without waiting for the next poll to miss. The usual single-refresh lease applies.
    """
    building = _building.get()
    if building is None:
        return None
    cache, key, base_key, build, generation, label = building

    def schedule() -> None:
        try:
            _schedule_refresh(cache, key, base_key, build, generation, label)
        except RuntimeError:  # no running loop (shutdown)
            pass

    return schedule


def _forget(key: str, task: asyncio.Task) -> None:
    if _refreshing.get(key) is task:
        _refreshing.pop(key, None)
    if not task.cancelled():
        task.exception()


def _record(served: Served) -> Served:
    """Note what was served on the request context, for the response headers and access log."""
    if _in_background.get():
        return served
    context = get_request_context()
    if context is not None and "cache" not in context.extra:
        context.extra["cache"] = served.state
        if served.age is not None:
            context.extra["cache_age_s"] = round(served.age, 1)
    return served


async def shutdown() -> None:
    """Cancel background reads still running when the worker stops."""
    tasks = list(_refreshing.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _refreshing.clear()

