"""
Work awaited through asyncio.shield whose caller leaves is not reported by asyncio as unhandled.

The project deletes behind the structured proxy and the raw proxy run in a spawned task the
request awaits shielded, so a disconnect cannot cut a revoke short. The console link identity
check is shared by every socket of one session. When the waiting caller is cancelled, shield drops
its callback, and a later failure of the task (a refused delete, a replaced instance) was logged by
asyncio as "Task exception was never retrieved" with a traceback at ERROR. It is the expected end
of work nobody waits for: one INFO line with its type.
"""

import asyncio
import gc
import logging
from types import SimpleNamespace
from typing import Any, Callable, Coroutine

import pytest

from app.routers import integrations
from app.services import key_console_socket, project_deletion, raw_project_delete


class _Refused(Exception):
    pass


async def _abandon(
    start: Callable[[], Coroutine[Any, Any, Any]], release: asyncio.Event, evict: Callable[[], None] = lambda: None
) -> list:
    loop = asyncio.get_running_loop()
    reports: list = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: reports.append(context))
    try:
        caller = asyncio.ensure_future(start())
        for _ in range(5):
            await asyncio.sleep(0)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        del caller
        release.set()
        for _ in range(10):
            await asyncio.sleep(0)
        evict()
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)
    return [r for r in reports if "never retrieved" in str(r.get("message", ""))]


def _late_lines(caplog: pytest.LogCaptureFixture) -> list:
    return [r.getMessage() for r in caplog.records if "failed after its caller stopped waiting" in r.getMessage()]


@pytest.fixture
def refused_delete(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    release = asyncio.Event()

    async def delete_for_integration(*_args: Any, **_kwargs: Any) -> Any:
        await release.wait()
        raise _Refused("project is not empty")

    monkeypatch.setattr(project_deletion, "delete_for_integration", delete_for_integration)
    return release


async def test_a_proxy_project_delete_whose_caller_left(refused_delete: asyncio.Event, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    request = SimpleNamespace(params={"name": "qa-proj"}, cluster_id="cluster-a", project=None)
    reports = await _abandon(lambda: integrations._delete_project_for_proxy(None, request, "key-1"), refused_delete)
    assert reports == []
    assert _late_lines(caplog) == ["project delete qa-proj on cluster-a failed after its caller stopped waiting: _Refused"]


async def test_a_raw_project_delete_whose_caller_left(refused_delete: asyncio.Event, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    reports = await _abandon(
        lambda: raw_project_delete.delete_through_core(
            None, None, cluster_id="cluster-a", name="qa-proj", scope_project="default",
            requester="key-1", full_url="https://cluster-a/1.0/projects/qa-proj", body=None,
        ),
        refused_delete,
    )
    assert reports == []
    assert _late_lines(caplog) == ["project delete qa-proj on cluster-a failed after its caller stopped waiting: _Refused"]


async def test_a_console_link_identity_check_whose_caller_left(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    release = asyncio.Event()

    async def same_instance(*_args: Any) -> None:
        await release.wait()
        raise _Refused("instance replaced")

    monkeypatch.setattr(key_console_socket, "_same_instance", same_instance)
    shared: dict = {}
    monkeypatch.setattr(key_console_socket, "_identity_reads", shared)
    principal = SimpleNamespace(session_digest="digest-1", label="key-1")
    # The shared entry is dropped once its interval passes; only then is the task collected.
    reports = await _abandon(
        lambda: key_console_socket._same_instance_shared(principal, None, 60.0), release, evict=shared.clear
    )
    assert reports == []
    assert _late_lines(caplog) == ["console link identity check failed after its caller stopped waiting: _Refused"]


async def test_a_caller_that_waits_still_gets_the_refusal(refused_delete: asyncio.Event, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    request = SimpleNamespace(params={"name": "qa-proj"}, cluster_id="cluster-a", project=None)
    refused_delete.set()
    with pytest.raises(_Refused):
        await integrations._delete_project_for_proxy(None, request, "key-1")
    assert _late_lines(caplog) == []



async def test_two_sockets_that_leave_one_shared_check_log_its_failure_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    release = asyncio.Event()

    async def same_instance(*_args: Any) -> None:
        await release.wait()
        raise _Refused("instance replaced")

    monkeypatch.setattr(key_console_socket, "_same_instance", same_instance)
    monkeypatch.setattr(key_console_socket, "_identity_reads", {})
    principal = SimpleNamespace(session_digest="digest-1", label="key-1")
    first = asyncio.ensure_future(key_console_socket._same_instance_shared(principal, None, 60.0))
    second = asyncio.ensure_future(key_console_socket._same_instance_shared(principal, None, 60.0))
    for _ in range(5):
        await asyncio.sleep(0)
    first.cancel()
    second.cancel()
    await asyncio.gather(first, second, return_exceptions=True)
    release.set()
    for _ in range(10):
        await asyncio.sleep(0)
    assert _late_lines(caplog) == ["console link identity check failed after its caller stopped waiting: _Refused"]
