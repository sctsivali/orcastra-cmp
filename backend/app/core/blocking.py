"""Bounded offload for blocking calls reached from an async path.

Three bounds, each with its own job: a socket timeout on the call itself (the only thing that
frees the worker thread), a wall-clock cap (how long the caller waits) and a bounded pool (how
much of the process one dead peer can pin). `asyncio.wait_for` supplies only the second.
Cancelling the await does not stop the thread, so a call with no socket timeout leaks a worker
for good, and the pool drains until one silent LXD cluster has taken the whole API down.

Stdlib and logging only. It must never import from app.services or app.routers, so any layer
can use it without an import cycle.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from functools import partial
from typing import Any, AsyncIterator, Callable, Dict, Iterable, List, Optional, TypeVar

import anyio

logger = logging.getLogger(__name__)

T = TypeVar("T")


class BlockingTimeout(Exception):
    """A bounded blocking call exceeded its wall-clock budget.

    The caller stops waiting; the call does not stop. `pending` is the still-running call, so a
    write route can act once it ends (`when_finished`), such as clearing the list caches that a
    write landing after the 504 would otherwise leave stale for a whole TTL.
    """

    def __init__(
        self,
        label: str,
        timeout: float,
        pending: Optional["asyncio.Future[Any]"] = None,
    ) -> None:
        self.label = label
        self.timeout = timeout
        self.pending = pending
        super().__init__(f"{label} timed out after {timeout}s")

    def when_finished(self, callback: Callable[[], None]) -> None:
        """Run `callback` on the loop once the abandoned call ends, or now if that is unknown."""
        def _run(_future: "asyncio.Future[Any]") -> None:
            try:
                callback()
            except Exception:  # noqa: BLE001 - a follow-up must never surface in the loop
                logger.warning("follow-up after %s failed", self.label, exc_info=True)

        if self.pending is None or self.pending.done():
            _run(self.pending)  # type: ignore[arg-type]
        else:
            self.pending.add_done_callback(_run)


class BlockingPoolFull(Exception):
    """The pool is saturated. Shed load rather than grow an unbounded queue."""

    def __init__(self, label: str, in_flight_count: int) -> None:
        self.label = label
        self.in_flight_count = in_flight_count
        super().__init__(f"{label} rejected: {in_flight_count} calls already in flight")


_counter_lock = threading.Lock()
_in_flight: Dict[int, int] = {}
_in_flight_by_key: Dict[tuple[int, str], int] = {}


def in_flight(executor: ThreadPoolExecutor) -> int:
    """Tracked in-flight count for a pool. Zero when the pool is untracked."""
    with _counter_lock:
        return _in_flight.get(id(executor), 0)


def in_flight_for_key(executor: ThreadPoolExecutor, concurrency_key: str) -> int:
    """Tracked in-flight count for one bounded peer such as an LXD cluster."""
    with _counter_lock:
        return _in_flight_by_key.get((id(executor), concurrency_key), 0)


async def drain_key(executor: ThreadPoolExecutor, concurrency_key: str) -> None:
    """Return once no admitted call for `concurrency_key` is still running on `executor`.

    A write route that timed out or was cancelled calls this before it leaves the lock it holds
    (a cluster-configuration or ownership lock), so a worker that is still talking to the daemon
    cannot outlive the decision that admitted it. Only keys admitted with
    `max_in_flight_per_key` are counted. The wait is bounded by the socket timeouts of the
    running call, which run_blocking requires.

    A cancellation that arrives during the wait is held until the worker has stopped, then
    raised. Requests run inside anyio task groups (Starlette's middleware), and anyio delivers a
    cancel again on every loop tick: the shielded scope keeps those away, where a plain retry
    loop would spin the CPU for the whole wait.
    """
    interrupted = False
    with anyio.CancelScope(shield=True):
        while in_flight_for_key(executor, concurrency_key):
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                # important: a cancellation must not end the wait, or the lock is released while
                # the worker can still submit a write.
                interrupted = True
    if interrupted:
        raise asyncio.CancelledError


def _acquire(
    executor: ThreadPoolExecutor,
    max_in_flight: Optional[int],
    label: str,
    concurrency_key: Optional[str],
    max_in_flight_per_key: Optional[int],
) -> bool:
    if max_in_flight_per_key is not None and not concurrency_key:
        raise ValueError("concurrency_key is required with max_in_flight_per_key")
    if max_in_flight is None and max_in_flight_per_key is None:
        return False
    executor_key = id(executor)
    peer_key = (
        (executor_key, concurrency_key)
        if concurrency_key is not None and max_in_flight_per_key is not None
        else None
    )
    with _counter_lock:
        current = _in_flight.get(executor_key, 0)
        if max_in_flight is not None and current >= max_in_flight:
            raise BlockingPoolFull(label, current)
        peer_current = _in_flight_by_key.get(peer_key, 0) if peer_key is not None else 0
        if max_in_flight_per_key is not None and peer_current >= max_in_flight_per_key:
            raise BlockingPoolFull(label, peer_current)
        _in_flight[executor_key] = current + 1
        if peer_key is not None:
            _in_flight_by_key[peer_key] = peer_current + 1
    return True


def _release(executor: ThreadPoolExecutor, concurrency_key: Optional[str]) -> None:
    executor_key = id(executor)
    with _counter_lock:
        current = _in_flight.get(executor_key, 0)
        if current <= 1:
            _in_flight.pop(executor_key, None)
        else:
            _in_flight[executor_key] = current - 1
        if concurrency_key is not None:
            peer_key = (executor_key, concurrency_key)
            peer_current = _in_flight_by_key.get(peer_key, 0)
            if peer_current <= 1:
                _in_flight_by_key.pop(peer_key, None)
            else:
                _in_flight_by_key[peer_key] = peer_current - 1


def _on_done(
    executor: ThreadPoolExecutor, concurrency_key: Optional[str], future: Any
) -> None:
    # Retrieve the exception so a call that failed after its wall-clock cap expired does not
    # surface later as "Future exception was never retrieved".
    try:
        if not future.cancelled():
            future.exception()
    except Exception:
        pass
    _release(executor, concurrency_key)


# One reporter per abandoned piece of work, however many callers left it.
_late_reporters: "weakref.WeakKeyDictionary[asyncio.Future[Any], Callable[[asyncio.Future[Any]], None]]" = (
    weakref.WeakKeyDictionary()
)


def report_late_failure(work: "asyncio.Future[Any]", label: str) -> None:
    """Read the outcome of work its caller stopped waiting for, and log a failure at INFO.

    asyncio.shield drops its own callback when the wait ends first, so nothing else reads the
    exception, and asyncio then logs "... exception was never retrieved" with a traceback at
    ERROR although the caller was already answered. Only the type is logged: an exception's text
    can carry request data.
    """
    if work in _late_reporters:
        return

    def _read(done: "asyncio.Future[Any]") -> None:
        _late_reporters.pop(done, None)
        if done.cancelled():
            return
        exc = done.exception()
        if exc is not None:
            logger.info("%s failed after its caller stopped waiting: %s", label, type(exc).__name__)

    _late_reporters[work] = _read
    work.add_done_callback(_read)


def _claim_late_outcome(work: "asyncio.Future[Any]") -> None:
    """A caller that waits for abandoned work after all reports its outcome itself."""
    reporter = _late_reporters.pop(work, None)
    if reporter is not None:
        work.remove_done_callback(reporter)


async def run_blocking(
    fn: Callable[..., T],
    *args: Any,
    timeout: float,
    label: str,
    executor: ThreadPoolExecutor,
    max_in_flight: Optional[int] = None,
    concurrency_key: Optional[str] = None,
    max_in_flight_per_key: Optional[int] = None,
    on_abandoned: Optional[Callable[["asyncio.Future[Any]"], None]] = None,
    **kwargs: Any,
) -> T:
    """Run ``fn(*args, **kwargs)`` on ``executor`` and stop waiting after ``timeout`` seconds.

    important: on expiry the worker thread keeps running until its own socket timeout fires.
    Callers MUST give ``fn`` a per-attempt socket timeout, otherwise the thread is lost for
    good and this helper only hides the leak behind a prompt error.

    ``concurrency_key`` and ``max_in_flight_per_key`` add a second bound for one upstream
    peer. This prevents a single unavailable cluster from consuming the entire shared pool.

    ``on_abandoned`` receives the still-running call when the caller is cancelled, so a write can
    act once it ends; a timeout hands the same call over as ``BlockingTimeout.pending``.

    Raises BlockingTimeout on expiry and BlockingPoolFull when either bound is saturated.
    Any exception raised by ``fn`` propagates unchanged.
    """
    tracked = _acquire(
        executor,
        max_in_flight,
        label,
        concurrency_key,
        max_in_flight_per_key,
    )
    # important: release only the peer count that _acquire took. A key passed without a per-key
    # bound is never counted, and releasing it would decrement another call's count for the same
    # peer, so drain_key would return while that call is still running.
    counted_key = concurrency_key if max_in_flight_per_key is not None else None
    loop = asyncio.get_running_loop()
    started = time.monotonic()

    # important: carry the caller's context into the worker. Unlike `asyncio.to_thread`,
    # `loop.run_in_executor` does not, and an unset ContextVar is the permissive value: the
    # org-scope filter in connection.get_client reads None as "no filter",
    # `org_scope.get_scope_cache_key` returns the Admin namespace ":scope=all", and
    # `org_scope.check_tenant_permission` treats a None ACL as full access, so it fails open.
    # The copy also keeps the request id and actor (core/request_context.py) on worker log lines.
    ctx = contextvars.copy_context()
    call = (
        partial(ctx.run, fn, *args, **kwargs)
        if kwargs
        else partial(ctx.run, fn, *args)
    )
    try:
        future = loop.run_in_executor(executor, call)
    except Exception:
        if tracked:
            _release(executor, counted_key)
        raise

    if tracked:
        # The shield below keeps `future` pending until the thread finishes, so this callback
        # fires then and not at cancellation. The in-flight count therefore shows how much of
        # the pool a dead peer still holds.
        future.add_done_callback(lambda f: _on_done(executor, counted_key, f))

    try:
        return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
    except asyncio.TimeoutError:
        logger.warning(
            "blocking call %s exceeded %.1fs; the worker thread runs on until its socket "
            "timeout fires (in_flight=%d)",
            label,
            timeout,
            in_flight(executor),
        )
        report_late_failure(future, f"blocking call {label}")
        raise BlockingTimeout(label, timeout, pending=future) from None
    except asyncio.CancelledError:
        report_late_failure(future, f"blocking call {label}")
        if on_abandoned is not None:
            on_abandoned(future)
        raise
    except Exception:
        logger.debug(
            "blocking call %s failed after %.2fs", label, time.monotonic() - started
        )
        raise


# A detail read of one peer. Below the console's 45 s request budget (frontend lib/api.ts), so the
# operator reads this answer rather than the browser's own timeout. A cold connect (a Vault read,
# a TLS handshake and a probe) plus a few (3, 8) daemon reads fit inside it.
PEER_READ_TIMEOUT: float = 35.0
# Reads of one peer that may run at once. Writes keep their own key, cap and pool.
PEER_READ_MAX_IN_FLIGHT: int = 4
# important: reads have a pool of their own. A detail read is open to a Tenant, and on a write
# route's pool a burst of slow reads would queue or shed a Partner's or Administrator's write.
PEER_READ_THREADS: int = 16
_peer_read_executor = ThreadPoolExecutor(max_workers=PEER_READ_THREADS, thread_name_prefix="peer_read")


async def run_peer_read(
    fn: Callable[..., T],
    *args: Any,
    peer: str,
    label: str,
    timeout: float = PEER_READ_TIMEOUT,
    **kwargs: Any,
) -> T:
    """`run_blocking` for a read of one peer, on the shared read pool.

    Bounded per peer (`read:<peer>`, so a dead cluster holds at most PEER_READ_MAX_IN_FLIGHT
    threads) and in total (the pool size, so a burst is shed with BlockingPoolFull instead of
    queueing past its wall clock). A read needs no drain: nothing it decided outlives it.
    """
    return await run_blocking(
        fn,
        *args,
        timeout=timeout,
        label=label,
        executor=_peer_read_executor,
        max_in_flight=PEER_READ_THREADS,
        concurrency_key=f"read:{peer}",
        max_in_flight_per_key=PEER_READ_MAX_IN_FLIGHT,
        **kwargs,
    )


async def settle_late_write(exc: BlockingTimeout, executor: ThreadPoolExecutor, key: str) -> Any:
    """The answer for a per-peer write (admitted with `max_in_flight_per_key=1`) past its wall clock.

    The caller holds a lock (cluster configuration, a migration fence decision) that must outlive
    the write, so it cannot answer before the worker stops: this drains it first. By then the
    outcome is known, and that is the answer: a write that finished late returns its result, and
    one that failed raises its own error for the route to map. Only when the outcome is unknown
    (no pending call, or one that was cancelled) does the BlockingTimeout itself propagate.
    """
    if exc.pending is not None:
        _claim_late_outcome(exc.pending)
    await drain_key(executor, key)
    late = exc.pending
    if late is None or not late.done() or late.cancelled():
        raise exc
    failure = late.exception()
    if failure is not None:
        logger.warning("%s failed after its %.0fs wall clock: %s", exc.label, exc.timeout, type(failure).__name__)
        raise failure from exc
    logger.warning("%s finished after its %.0fs wall clock", exc.label, exc.timeout)
    return late.result()


def map_in_threads(fn: Callable[[Any], T], items: Iterable[Any], *, width: int = 8) -> List[T]:
    """`[fn(item) for item in items]` with up to `width` calls at a time. Order is kept.

    For a worker thread that makes several independent round trips to one peer. Call it off the
    event loop. Each call runs in a copy of the caller's context; the first exception propagates once
    the calls already running have ended, so `fn` handles what it can survive.
    """
    work = list(items)
    if len(work) < 2:
        return [fn(item) for item in work]
    with ThreadPoolExecutor(max_workers=min(width, len(work)), thread_name_prefix="map") as pool:
        futures = [pool.submit(contextvars.copy_context().run, fn, item) for item in work]
        try:
            return [future.result() for future in futures]
        except BaseException:
            pool.shutdown(wait=False, cancel_futures=True)
            raise


async def run_to_completion(fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """`asyncio.to_thread`, except that a cancelled caller waits for the thread before re-raising.

    For a daemon write made inside a guard or lock the caller is about to leave: without the
    wait, a cancelled request would release the guard while the write is still running.
    """
    future = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        with anyio.CancelScope(shield=True):
            while not future.done():
                try:
                    await asyncio.wait({future})
                except asyncio.CancelledError:
                    continue
        if not future.cancelled() and future.exception() is not None:
            logger.warning("a write outlived its cancelled request and failed: %s",
                           type(future.exception()).__name__)
        raise


# Writes to one peer that run outside a router's own pool. Threads, not requests: each lane admits
# one write per peer, so a stuck cluster holds one thread per lane.
PEER_WRITE_THREADS: int = 16
_peer_write_executor = ThreadPoolExecutor(max_workers=PEER_WRITE_THREADS, thread_name_prefix="peer_write")
_write_turns: "weakref.WeakValueDictionary[str, asyncio.Lock]" = weakref.WeakValueDictionary()


@asynccontextmanager
async def peer_turn(lane: str, peer: str, wait_seconds: float, *, label: str = "") -> AsyncIterator[None]:
    """Queue behind the other holders of this lane and peer in this process, or raise BlockingPoolFull."""
    key = f"{lane}:{peer}"
    turn = _write_turns.get(key)
    if turn is None:
        turn = _write_turns[key] = asyncio.Lock()
    try:
        await asyncio.wait_for(turn.acquire(), timeout=wait_seconds)
    except asyncio.TimeoutError:
        raise BlockingPoolFull(label or key, 1) from None
    try:
        yield
    finally:
        turn.release()


async def run_peer_write(
    fn: Callable[..., T],
    *args: Any,
    peer: str,
    lane: str,
    label: str,
    timeout: float,
    wait_for_turn: Optional[float] = None,
    after_cancel: Optional[Callable[[], None]] = None,
) -> T:
    """`run_blocking` for a write to one peer: one at a time per `lane`, and it never outlives the call.

    The answer comes once the worker has stopped, so a lock the caller holds covers the whole
    write (settle_late_write). A cancelled caller waits for the worker too; `after_cancel` then
    runs, for example to clear the lists the write may have changed.

    A lane that is taken sheds with BlockingPoolFull. A caller that holds no lock of its own passes
    `wait_for_turn`, the seconds to queue behind the writes ahead of it in this process.
    """
    key = f"{lane}:{peer}"

    async def _run() -> T:
        try:
            try:
                return await run_blocking(
                    fn,
                    *args,
                    timeout=timeout,
                    label=label,
                    executor=_peer_write_executor,
                    max_in_flight=PEER_WRITE_THREADS,
                    concurrency_key=key,
                    max_in_flight_per_key=1,
                )
            except BlockingTimeout as exc:
                return await settle_late_write(exc, _peer_write_executor, key)
        except asyncio.CancelledError:
            try:
                await drain_key(_peer_write_executor, key)
            finally:
                if after_cancel is not None:
                    after_cancel()
            raise

    if wait_for_turn is None:
        return await _run()
    async with peer_turn(lane, peer, wait_for_turn, label=label):
        return await _run()
