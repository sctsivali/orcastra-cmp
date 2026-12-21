"""An operator's kill ends a console or terminal session the dashboard relays.

LXD marks exec and console operations may_cancel=false, so the DELETE the kill routes sent was
refused: the Sessions page reported the failure and the customer's shell stayed open. The kill now
asks the worker that relays the operation to close it. That worker reads the request at its next
registry beat, tells the browser an operator ended the session, and lets the operation's sockets
go, which ends the operation on the cluster.
"""

import asyncio
import json
import logging

import pytest

from app.core import ws_close
from app.routers import console
from app.services import session_tracker
from app.services.interactive_relay import CLOSE_NORMAL, OPERATOR_ENDED
from app.services.session_models import SessionProtocol
from app.services.session_registry import get_session_registry
from tests._interactive_fakes import FakeBrowser
from tests.session_fakes import install_fake_registry, reset_session_singletons
from tests.test_console_session_project_boundaries import (
    HOST,
    INSTANCE,
    PROJECT,
    _install_service,
    _operation,
    _Response,
)
from tests.test_terminal_transport_keeps_bytes_and_ends_honestly import lxd, proxy, wait_until  # noqa: F401


@pytest.fixture()
def shared():
    reset_session_singletons()
    fake = install_fake_registry()
    yield fake
    reset_session_singletons()


# ---- the shared stop request -------------------------------------------------------------


TARGET = f"{PROJECT}/{INSTANCE}"


async def test_a_stop_request_is_taken_once_by_the_worker_holding_it(shared) -> None:
    registry = get_session_registry()
    await registry.request_stop(HOST, "op-1", project=PROJECT, instance=INSTANCE)
    assert await registry.take_stops([(HOST, "op-1"), (HOST, "op-2")]) == {"op-1": TARGET}
    assert await registry.take_stops([(HOST, "op-1"), (HOST, "op-2")]) == {}


async def test_a_stop_request_names_its_cluster(shared) -> None:
    """A kill on one cluster never reaches a session on another, whatever its operation id."""
    registry = get_session_registry()
    await registry.request_stop("partner-cluster", "op-1", project=PROJECT, instance=INSTANCE)
    assert await registry.take_stops([(HOST, "op-1")]) == {}


async def test_a_withdrawn_stop_request_stops_nothing(shared) -> None:
    registry = get_session_registry()
    await registry.request_stop(HOST, "op-1", project=PROJECT, instance=INSTANCE)
    await registry.withdraw_stop(HOST, "op-1")
    assert await registry.take_stops([(HOST, "op-1")]) == {}


async def test_without_redis_there_is_no_stop_request(shared) -> None:
    shared.fail_next = 2
    registry = get_session_registry()
    await registry.request_stop(HOST, "op-1", project=PROJECT, instance=INSTANCE)
    assert await registry.take_stops([(HOST, "op-1")]) == {}


async def test_an_end_mark_names_its_cluster(shared) -> None:
    registry = get_session_registry()
    await registry.mark_ended("partner-cluster", "op-1", "terminated")
    assert await registry.take_ended(HOST, "op-1") is None
    assert await registry.take_ended("partner-cluster", "op-1") == "terminated"


# ---- the worker holding the session ------------------------------------------------------


def _tracker(monkeypatch) -> session_tracker.SessionTracker:
    monkeypatch.setattr(session_tracker, "fire_and_forget_connect", lambda **_: None)
    monkeypatch.setattr(session_tracker, "fire_and_forget_disconnect", lambda **_: None)
    return session_tracker.SessionTracker()


def _register(tracker, session_id: str, stops: list, instance: str = INSTANCE) -> None:
    async def stop() -> None:
        stops.append(session_id)

    # The same person and instance each time: register() marks the earlier one stale, though
    # its relay is still running and must still be stoppable.
    tracker.register(
        session_id=session_id, instance_name=instance, host=HOST, project=PROJECT,
        protocol=SessionProtocol.TERMINAL, stop=stop,
    )


async def test_the_worker_stops_the_session_a_kill_asked_for(monkeypatch, shared) -> None:
    tracker, stops = _tracker(monkeypatch), []
    _register(tracker, "op-1", stops)
    _register(tracker, "op-2", stops)
    await get_session_registry().request_stop(HOST, "op-1", project=PROJECT, instance=INSTANCE)
    await tracker.honour_stop_requests()
    await asyncio.sleep(0)
    assert stops == ["op-1"]


async def test_a_stop_for_another_instance_is_not_honoured(monkeypatch, shared) -> None:
    """The route names the instance it authorized; a session of another one stays open."""
    tracker, stops = _tracker(monkeypatch), []
    _register(tracker, "op-1", stops, instance="someone-else")
    await get_session_registry().request_stop(HOST, "op-1", project=PROJECT, instance=INSTANCE)
    await tracker.honour_stop_requests()
    await asyncio.sleep(0)
    assert stops == []


async def test_a_session_that_ended_is_not_stopped_again(monkeypatch, shared) -> None:
    tracker, stops = _tracker(monkeypatch), []
    monkeypatch.setattr(session_tracker, "_spawn", lambda coro: coro.close())
    _register(tracker, "op-1", stops)
    tracker.unregister("op-1")
    await get_session_registry().request_stop(HOST, "op-1", project=PROJECT, instance=INSTANCE)
    await tracker.honour_stop_requests()
    await asyncio.sleep(0)
    assert stops == []
    # The request stays for the worker that does hold it.
    assert await get_session_registry().take_stops([(HOST, "op-1")]) == {"op-1": TARGET}


# ---- the relay ---------------------------------------------------------------------------


async def test_a_stopped_terminal_tells_the_browser_and_records_the_kill(lxd) -> None:  # noqa: F811
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    relay = proxy(browser)
    task = asyncio.create_task(relay.run())
    await wait_until(lambda: "wss://c/data" in lxd["sockets"], "the data socket")
    [registered] = lxd["tracker"].registered
    await registered["stop"]()
    await asyncio.wait_for(task, 2)
    assert browser.closed == (CLOSE_NORMAL, OPERATOR_ENDED)
    assert lxd["sockets"]["wss://c/data"].closed.is_set()
    assert lxd["tracker"].ended == [("exec-1", "terminated")]


def test_the_sentence_is_short_enough_for_a_close_frame() -> None:
    assert len(OPERATOR_ENDED.encode("utf-8")) <= ws_close.MAX_REASON_BYTES


# ---- the kill routes ---------------------------------------------------------------------


class _RefusingEndpoint:
    """An exec or console operation: LXD refuses the DELETE, and it ends when its sockets go."""

    def __init__(self, metadata: dict, *, ends_after: int | None) -> None:
        self.metadata = {**metadata, "may_cancel": False, "status_code": 103}
        self.ends_after = ends_after
        self.get_calls: list = []
        self.delete_calls: list = []

    def get(self, **kwargs):
        self.get_calls.append(kwargs)
        # The kill route reads the metadata once before it acts.
        if self.ends_after is not None and len(self.get_calls) > self.ends_after:
            return _Response(404, None)
        return _Response(200, self.metadata)

    def delete(self, **kwargs):
        self.delete_calls.append(kwargs)
        return _Response(403, {})


def _routes(monkeypatch, rows, *, ends_after):
    operations = _install_service(monkeypatch, rows)
    for row in rows:
        operations.endpoints[row["id"]] = _RefusingEndpoint(row, ends_after=ends_after)
    monkeypatch.setattr(console, "verify_project_access", lambda host, project: PROJECT)
    monkeypatch.setattr(console, "_STOP_POLL_SECONDS", 0.01)
    monkeypatch.setattr(console, "_STOP_WAIT_SECONDS", 0.2)
    return operations


def _kill_one(operation_id: str):
    return asyncio.run(console.kill_active_session(INSTANCE, operation_id, host=HOST, project=PROJECT, _=None, _rbac=None))


def _kill_all():
    return asyncio.run(console.kill_all_sessions(INSTANCE, host=HOST, project=PROJECT, _=None, _rbac=None))


def test_a_kill_lxd_will_not_cancel_asks_the_relay_and_waits_for_the_end(monkeypatch, shared) -> None:
    operations = _routes(monkeypatch, [_operation("op-a")], ends_after=3)
    result = _kill_one("op-a")
    assert result.success is True
    endpoint = operations.endpoints["op-a"]
    assert endpoint.delete_calls == []  # may_cancel is false: no DELETE LXD would refuse
    registry = get_session_registry()
    assert asyncio.run(registry.take_ended(HOST, "op-a")) == "terminated"


def test_the_stop_request_names_the_operation(monkeypatch, shared) -> None:
    _routes(monkeypatch, [_operation("op-a")], ends_after=None)
    seen: list = []
    real = get_session_registry().request_stop

    async def spy(host: str, session_id: str, **target) -> None:
        seen.append((host, session_id, target))
        await real(host, session_id, **target)

    monkeypatch.setattr(get_session_registry(), "request_stop", spy)
    _kill_one("op-a")
    assert seen == [(HOST, "op-a", {"project": PROJECT, "instance": INSTANCE})]


def test_a_session_nobody_here_relays_is_reported_as_still_running(monkeypatch, shared) -> None:
    _routes(monkeypatch, [_operation("op-a")], ends_after=None)
    result = _kill_one("op-a")
    assert result.success is False
    assert result.error == "Failed to terminate session - operation still exists"
    registry = get_session_registry()
    assert asyncio.run(registry.take_ended(HOST, "op-a")) is None
    assert asyncio.run(registry.take_stops([(HOST, "op-a")])) == {}


def test_an_operation_that_finished_counts_as_ended(monkeypatch, shared) -> None:
    operations = _routes(monkeypatch, [_operation("op-a")], ends_after=None)
    endpoint = operations.endpoints["op-a"]
    calls = {"n": 0}

    def get(**kwargs):
        calls["n"] += 1
        status = 103 if calls["n"] == 1 else 200  # Running, then Success
        return _Response(200, {**endpoint.metadata, "status_code": status})

    endpoint.get = get
    assert _kill_one("op-a").success is True


def test_kill_all_stops_every_console_operation_at_once(monkeypatch, shared) -> None:
    _routes(monkeypatch, [_operation("op-a"), _operation("op-b")], ends_after=1)
    result = _kill_all()
    assert result.success is True
    assert result.message == f"Killed 2 console session(s) for {INSTANCE}"
    registry = get_session_registry()
    assert asyncio.run(registry.take_ended(HOST, "op-a")) == "terminated"
    assert asyncio.run(registry.take_ended(HOST, "op-b")) == "terminated"


def test_kill_all_reports_what_stayed_open(monkeypatch, shared) -> None:
    _routes(monkeypatch, [_operation("op-a")], ends_after=None)
    result = _kill_all()
    assert result.success is False
    assert result.error == "Killed 0 console session(s), but 1 session(s) could not be terminated"


def test_a_busy_pool_is_retried_until_the_operation_ends(monkeypatch, shared) -> None:
    from app.core.blocking import BlockingPoolFull

    operations = _routes(monkeypatch, [_operation("op-a")], ends_after=3)
    endpoint = operations.endpoints["op-a"]
    real_get, calls = endpoint.get, {"n": 0}

    def get(**kwargs):
        calls["n"] += 1
        if calls["n"] == 2:  # the first poll finds the pool full
            raise BlockingPoolFull("console", 8)
        return real_get(**kwargs)

    endpoint.get = get
    assert _kill_one("op-a").success is True


def test_kill_all_ends_a_bounded_number_of_operations(monkeypatch, shared) -> None:
    monkeypatch.setattr(console, "_KILL_ALL_MAX_OPERATIONS", 2)
    rows = [_operation(f"op-{n}") for n in range(5)]
    operations = _routes(monkeypatch, rows, ends_after=1)
    result = _kill_all()
    assert result.success is False
    assert result.error == "Killed 2 console session(s), but 3 session(s) could not be terminated"
    touched = [op for op, endpoint in operations.endpoints.items() if endpoint.get_calls]
    assert touched == ["op-0", "op-1"]


def test_kill_all_runs_a_few_at_a_time(monkeypatch, shared) -> None:
    monkeypatch.setattr(console, "_KILL_ALL_CONCURRENCY", 2)
    rows = [_operation(f"op-{n}") for n in range(6)]
    _routes(monkeypatch, rows, ends_after=1)
    running = {"now": 0, "most": 0}
    real = console._end_console_operation

    async def counted(*args, **kwargs):
        running["now"] += 1
        running["most"] = max(running["most"], running["now"])
        try:
            return await real(*args, **kwargs)
        finally:
            running["now"] -= 1

    monkeypatch.setattr(console, "_end_console_operation", counted)
    assert _kill_all().success is True
    assert running["most"] == 2


async def test_a_kill_while_the_terminal_sockets_open_ends_the_session(lxd, monkeypatch, caplog) -> None:  # noqa: F811
    """A kill that lands between the session's registration and its sockets being assigned.

    stop_relay can then close only the browser. The proxy used to go on, tell a closed browser
    "ready" and relay, which in production failed the send and logged "Terminal proxy failed".
    """
    from app.services import terminal_proxy

    opened = terminal_proxy.open_lxd_socket
    gate = asyncio.Event()

    async def slow_control(url, ssl_context, *, pin, timeout, max_size=None):
        socket = await opened(url, ssl_context, pin=pin, timeout=timeout, max_size=max_size)
        if url.endswith("/control"):
            await gate.wait()
        return socket

    monkeypatch.setattr(terminal_proxy, "open_lxd_socket", slow_control)
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    relay = proxy(browser)
    task = asyncio.create_task(relay.run())
    await wait_until(lambda: "wss://c/control" in lxd["sockets"], "the control socket opening")
    [registered] = lxd["tracker"].registered
    await registered["stop"]()
    gate.set()
    await asyncio.wait_for(task, 2)
    assert browser.closed == (CLOSE_NORMAL, OPERATOR_ENDED)
    assert ("json", {"type": "ready"}) not in browser.sent
    assert lxd["sockets"]["wss://c/data"].closed.is_set()
    assert lxd["sockets"]["wss://c/control"].closed.is_set()
    assert lxd["tracker"].ended == [("exec-1", "terminated")]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


class _StrictBrowser(FakeBrowser):
    """Refuses a send after the close, as Starlette's WebSocket does."""

    async def send_json(self, body) -> None:
        if self.closed is not None:
            raise RuntimeError('Cannot call "send" once a close message has been sent.')
        await super().send_json(body)


async def test_a_kill_as_the_terminal_leaves_its_admission_is_not_a_proxy_failure(lxd, monkeypatch, caplog) -> None:  # noqa: F811
    """The session is registered inside the admission guard, and leaving the guard waits on the
    database. A kill there closes the browser before the "session" frame is sent; that send then
    fails. It is the kill, not a failed terminal."""
    from contextlib import asynccontextmanager

    from app.services import terminal_proxy

    @asynccontextmanager
    async def admitted_then_killed(**_kwargs):
        yield
        [registered] = lxd["tracker"].registered
        await registered["stop"]()

    monkeypatch.setattr(terminal_proxy, "guard_instance_mutation", admitted_then_killed)
    browser = _StrictBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    await asyncio.wait_for(proxy(browser).run(), 2)

    assert browser.closed == (CLOSE_NORMAL, OPERATOR_ENDED)
    assert lxd["tracker"].ended == [("exec-1", "terminated")]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
