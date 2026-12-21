"""
A worker that fails after its caller stopped waiting is not reported by asyncio as unhandled.

run_blocking awaits the worker through asyncio.shield, and shield drops its own callback when the
wait ends first, so nothing reads the worker's late exception. asyncio then logs "Future
exception was never retrieved" with a traceback at ERROR. On dev that fired for API key checks
during a short Vault outage although each caller had already been answered 503. The caller has
been told, so the late failure is logged once at INFO (its type only), bounded pool or not.
"""

import asyncio
import gc
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.core.blocking import BlockingTimeout, run_blocking


async def _late_failure_reports(bounded: bool, *, cancel: bool) -> list:
    loop = asyncio.get_running_loop()
    reports: list = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: reports.append(context))
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test_late_failure")
    release = threading.Event()

    def fail_late() -> None:
        release.wait(5)
        raise RuntimeError("the secret store went away")

    bounds = {"max_in_flight": 1} if bounded else {}
    try:
        call = asyncio.ensure_future(
            run_blocking(fail_late, timeout=0.05 if not cancel else 30, label="late", executor=pool, **bounds)
        )
        if cancel:
            # A caller that leaves (a disconnected client) cancels the await instead of timing out.
            await asyncio.sleep(0.05)
            call.cancel()
        with pytest.raises((BlockingTimeout, asyncio.CancelledError)):
            await call
        del call
        release.set()
        pool.shutdown(wait=True)
        # The asyncio future completes through call_soon_threadsafe; let that and its callbacks run.
        for _ in range(5):
            await asyncio.sleep(0)
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)
    return [r for r in reports if "never retrieved" in str(r.get("message", ""))]


def _late_lines(caplog: pytest.LogCaptureFixture) -> list:
    return [
        (r.levelno, r.getMessage()) for r in caplog.records
        if "failed after its caller stopped waiting" in r.getMessage()
    ]


@pytest.mark.parametrize("bounded", [False, True], ids=["unbounded pool", "bounded pool"])
async def test_a_failure_after_the_timeout_is_not_reported_as_unhandled(
    bounded: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.core.blocking")
    assert await _late_failure_reports(bounded, cancel=False) == []
    # Still visible, once, at INFO, by type only.
    assert _late_lines(caplog) == [(logging.INFO, "blocking call late failed after its caller stopped waiting: RuntimeError")]


@pytest.mark.parametrize("bounded", [False, True], ids=["unbounded pool", "bounded pool"])
async def test_a_failure_after_the_caller_left_is_not_reported_as_unhandled(
    bounded: bool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.core.blocking")
    assert await _late_failure_reports(bounded, cancel=True) == []
    assert _late_lines(caplog) == [(logging.INFO, "blocking call late failed after its caller stopped waiting: RuntimeError")]


async def test_a_failure_the_caller_waited_for_is_not_reported_as_late(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.core.blocking")
    pool = ThreadPoolExecutor(max_workers=1)

    def fail_now() -> None:
        raise RuntimeError("refused")

    with pytest.raises(RuntimeError):
        await run_blocking(fail_now, timeout=5, label="now", executor=pool)
    pool.shutdown(wait=True)
    assert _late_lines(caplog) == []



async def test_a_write_lane_that_settles_its_late_failure_logs_it_once(caplog: pytest.LogCaptureFixture) -> None:
    """settle_late_write waits for the abandoned write and logs its failure itself."""
    from app.core.blocking import settle_late_write

    caplog.set_level(logging.INFO, logger="app.core.blocking")
    pool = ThreadPoolExecutor(max_workers=1)
    release = threading.Event()

    def fail_late() -> None:
        release.wait(5)
        raise RuntimeError("refused")

    try:
        await run_blocking(
            fail_late, timeout=0.05, label="write", executor=pool,
            max_in_flight=1, concurrency_key="peer", max_in_flight_per_key=1,
        )
    except BlockingTimeout as exc:
        release.set()
        with pytest.raises(RuntimeError):
            await settle_late_write(exc, pool, "peer")
    for _ in range(5):
        await asyncio.sleep(0)
    pool.shutdown(wait=True)
    assert _late_lines(caplog) == []
    assert [r.getMessage() for r in caplog.records if "wall clock" in r.getMessage()] == [
        "write failed after its 0s wall clock: RuntimeError"
    ]
