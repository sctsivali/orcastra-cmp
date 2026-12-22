"""run_peer_write: one write at a time per peer and lane, answered once its worker has stopped."""

import asyncio
import threading
from typing import List

import pytest

from app.core.blocking import BlockingPoolFull, run_peer_write


class Held:
    """A write that stays in its worker thread until the test releases it."""

    def __init__(self, result: str = "done") -> None:
        self.arrived = threading.Event()
        self.release = threading.Event()
        self.ended = False
        self.result = result

    def __call__(self) -> str:
        self.arrived.set()
        assert self.release.wait(10)
        self.ended = True
        return self.result


def _write(fn, peer: str = "c1", timeout: float = 10.0, **kwargs):
    return asyncio.create_task(run_peer_write(fn, peer=peer, lane="t", label="t", timeout=timeout, **kwargs))


async def test_a_second_write_is_shed_while_one_runs_and_another_peer_is_not() -> None:
    held = Held()
    first = _write(held)
    assert await asyncio.to_thread(held.arrived.wait, 5)
    with pytest.raises(BlockingPoolFull):
        await _write(lambda: "second")
    assert await _write(lambda: "other", peer="c2") == "other"
    held.release.set()
    assert await first == "done"


async def test_a_queued_write_runs_after_the_one_ahead() -> None:
    held, order = Held(), []
    first = _write(held, wait_for_turn=5)
    assert await asyncio.to_thread(held.arrived.wait, 5)
    second = _write(lambda: order.append(held.ended), wait_for_turn=5)
    await asyncio.sleep(0)
    assert order == []
    held.release.set()
    await asyncio.gather(first, second)
    assert order == [True]


async def test_a_queue_that_does_not_move_is_shed() -> None:
    held = Held()
    first = _write(held, wait_for_turn=5)
    assert await asyncio.to_thread(held.arrived.wait, 5)
    with pytest.raises(BlockingPoolFull):
        await _write(lambda: None, wait_for_turn=0.01)
    held.release.set()
    await first


async def test_a_write_past_its_wall_clock_answers_with_its_real_outcome() -> None:
    held = Held("landed")
    write = _write(held, timeout=0.01)
    assert await asyncio.to_thread(held.arrived.wait, 5)
    await asyncio.sleep(0.05)
    assert not write.done()
    held.release.set()
    assert await write == "landed"


@pytest.mark.parametrize("timeout", [10.0, 0.01])
async def test_a_cancelled_write_waits_for_its_worker_then_follows_up(timeout: float) -> None:
    held, followed = Held(), []  # type: Held, List[bool]
    write = _write(held, timeout=timeout, after_cancel=lambda: followed.append(held.ended))
    assert await asyncio.to_thread(held.arrived.wait, 5)
    await asyncio.sleep(0.05)
    write.cancel()
    await asyncio.sleep(0.05)
    assert not write.done() and followed == []
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await write
    assert followed == [True]
