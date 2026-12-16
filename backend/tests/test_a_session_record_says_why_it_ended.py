"""A console or terminal session's disconnect row says why it ended.

A socket closed because its key was revoked, its access ended or its break-glass grant expired
used to leave the same disconnect row as a customer closing the tab, so the session history could
not answer "was it cut off, and why?". Migration 052 adds `end_reason`, and every server-side close
records the token it closed with. When the server did not end it, the proxy says which side did.
"""

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.core import ws_close
from app.models.db_models import SessionAuditLog
from app.services import session_audit, session_tracker, ws_session_guard
from app.services.session_models import SessionProtocol
from tests._interactive_fakes import FakeBrowser
from tests.test_terminal_transport_keeps_bytes_and_ends_honestly import lxd, proxy, wait_until  # noqa: F401

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def _migration():
    path = next(VERSIONS.glob("*_052_session_audit_end_reason.py"))
    spec = importlib.util.spec_from_file_location("m052", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ── the column ───────────────────────────────────────────────────────────────────────────────────

def test_the_revision_follows_051() -> None:
    module = _migration()
    assert (module.revision, module.down_revision) == ("052_session_audit_end_reason", "051_credential_sources")


def test_upgrade_adds_a_nullable_reason_and_downgrade_removes_it(monkeypatch) -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE session_audit_logs (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, event_type TEXT)"
        ))
        conn.execute(text("INSERT INTO session_audit_logs (session_id, event_type) VALUES ('s-1', 'disconnect')"))
        module = _migration()
        monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(conn)))

        module.upgrade()
        columns = {c["name"]: c for c in inspect(conn).get_columns("session_audit_logs")}
        assert columns["end_reason"]["nullable"]
        assert conn.execute(text("SELECT end_reason FROM session_audit_logs")).scalar() is None

        module.downgrade()
        assert "end_reason" not in {c["name"] for c in inspect(conn).get_columns("session_audit_logs")}
        assert conn.execute(text("SELECT count(*) FROM session_audit_logs")).scalar() == 1


def test_the_model_matches_the_migration() -> None:
    column = SessionAuditLog.__table__.c.end_reason
    assert column.type.length == ws_close.MAX_REASON_BYTES and column.nullable


# ── the record ───────────────────────────────────────────────────────────────────────────────────

def test_the_disconnect_row_carries_the_reason(monkeypatch) -> None:
    written: List[Dict[str, Any]] = []

    async def capture(entry: Dict[str, Any]) -> None:
        written.append(entry)

    monkeypatch.setattr(session_audit, "_write_audit_with_retry", capture)
    asyncio.run(session_audit.log_session_disconnect(
        session_id="s-1", instance_name="web-1", host="lab-1", project="default", protocol="websocket-terminal",
        user_id="u-1", user_email="op@example.test", user_role="admin", duration_seconds=3,
        download_bytes=1, upload_bytes=2, end_reason="access_revoked:access_ended",
    ))
    assert written[0]["end_reason"] == "access_revoked:access_ended"


def test_the_tracker_hands_the_reason_to_the_disconnect_row(monkeypatch) -> None:
    sent: List[Dict[str, Any]] = []
    monkeypatch.setattr(session_tracker, "fire_and_forget_connect", lambda **_: None)
    monkeypatch.setattr(session_tracker, "fire_and_forget_disconnect", lambda **kwargs: sent.append(kwargs))
    monkeypatch.setattr(session_tracker, "_spawn", lambda coro: coro.close())
    tracker = session_tracker.SessionTracker()
    tracker.register("s-1", "web-1", "lab-1", "default", SessionProtocol.TERMINAL)
    tracker.unregister("s-1", end_reason="break_glass_expired")
    assert sent[0]["end_reason"] == "break_glass_expired"


# ── who ended it ─────────────────────────────────────────────────────────────────────────────────

def test_a_server_close_is_noted_on_the_socket_as_a_token() -> None:
    socket = SimpleNamespace(state=SimpleNamespace())
    ws_close.note_server_close(socket, "Session ended")
    assert ws_close.server_close_reason(socket) == "session_ended"
    assert ws_close.server_close_reason(SimpleNamespace()) is None


def test_the_first_close_is_the_one_that_ended_it() -> None:
    socket = SimpleNamespace(state=SimpleNamespace())
    ws_close.note_server_close(socket, "access_revoked:access_ended")
    ws_close.note_server_close(socket, "upstream_closed")
    assert ws_close.server_close_reason(socket) == "access_revoked:access_ended"


@pytest.mark.parametrize(
    ("code", "reason"),
    [(1000, "upstream_closed"), (1011, "upstream_lost"), (4404, "setup_failed"), (1012, "powered_down"),
     (4409, "taken_over"), (ws_close.FENCED, "migration_fenced")],
)
def test_a_relay_close_is_named_by_its_code(code: int, reason: str) -> None:
    from app.services.interactive_relay import close_browser

    browser = FakeBrowser()
    asyncio.run(close_browser(browser, code, "migration_fenced" if code == ws_close.FENCED else "A sentence for the page"))
    assert ws_close.server_close_reason(browser) == reason


def test_a_persons_revoked_socket_notes_why(monkeypatch) -> None:
    class Socket:
        def __init__(self) -> None:
            self.state = SimpleNamespace()
            self.closed: Any = None

        async def close(self, code: int, reason: str) -> None:
            self.closed = (code, reason)

    socket = Socket()
    asyncio.run(ws_session_guard._close(socket, ws_close.FORBIDDEN, "access_revoked:role_removed"))
    assert ws_close.server_close_reason(socket) == "access_revoked:role_removed"


def _ended(lxd) -> str:  # noqa: F811 - the fixture
    [(session_id, reason)] = lxd["tracker"].ended
    return reason


async def test_a_browser_that_leaves_is_recorded_as_the_client_closing(lxd) -> None:  # noqa: F811
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    task = asyncio.create_task(proxy(browser).run())
    await wait_until(lambda: "wss://c/data" in lxd["sockets"], "the data socket")
    browser.leave()
    await task
    assert _ended(lxd) == "client_closed"


async def test_a_shell_that_exits_is_recorded_as_the_upstream_closing(lxd) -> None:  # noqa: F811
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    task = asyncio.create_task(proxy(browser).run())
    await wait_until(lambda: "wss://c/data" in lxd["sockets"], "the data socket")
    lxd["sockets"]["wss://c/data"].end()
    await task
    assert _ended(lxd) == "upstream_closed"


async def test_a_lost_cluster_connection_is_recorded_as_lost(lxd) -> None:  # noqa: F811
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    task = asyncio.create_task(proxy(browser).run())
    await wait_until(lambda: "wss://c/data" in lxd["sockets"], "the data socket")
    lxd["sockets"]["wss://c/data"].break_off()
    await task
    assert _ended(lxd) == "upstream_lost"


async def test_the_reason_the_server_closed_with_wins_over_the_relay(lxd) -> None:  # noqa: F811
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    task = asyncio.create_task(proxy(browser).run())
    await wait_until(lambda: "wss://c/data" in lxd["sockets"], "the data socket")
    # The re-check closed it: to the relay this looks like the browser leaving.
    ws_close.note_server_close(browser, "access_revoked:access_ended")
    browser.leave()
    await task
    assert _ended(lxd) == "access_revoked:access_ended"


def test_the_terminal_session_frame_names_no_cluster(lxd) -> None:  # noqa: F811
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))

    async def run() -> None:
        task = asyncio.create_task(proxy(browser).run())
        await wait_until(lambda: "wss://c/data" in lxd["sockets"], "the data socket")
        browser.leave()
        await task

    asyncio.run(run())
    [frame] = [p for k, p in browser.sent if k == "json" and p.get("type") == "session"]
    assert set(frame) == {"type", "session_id"}


@pytest.mark.parametrize("reason", ["x" * 200, "bad reason\nwith control"])
def test_a_reason_is_bounded_to_the_column(reason: str) -> None:
    socket = SimpleNamespace(state=SimpleNamespace())
    ws_close.note_server_close(socket, reason)
    noted = ws_close.server_close_reason(socket)
    assert noted is not None and len(noted.encode()) <= ws_close.MAX_REASON_BYTES and "\n" not in noted


# ── an operator ending it ────────────────────────────────────────────────────────────────────────
# The kill route deletes the LXD operation, which the relay sees as the shell going away, possibly
# on another worker. The route leaves a short shared mark the relay reads at its end.

from tests.session_fakes import install_fake_registry, reset_session_singletons  # noqa: E402
from app.services.session_registry import get_session_registry  # noqa: E402


@pytest.fixture()
def shared():
    reset_session_singletons()
    fake = install_fake_registry()
    yield fake
    reset_session_singletons()


async def test_an_end_mark_is_read_once(shared) -> None:
    registry = get_session_registry()
    await registry.mark_ended("c", "op-1", "terminated")
    assert await registry.take_ended("c", "op-1") == "terminated"
    assert await registry.take_ended("c", "op-1") is None


async def test_an_end_mark_without_redis_is_nothing(shared) -> None:
    shared.fail_next = 2
    registry = get_session_registry()
    await registry.mark_ended("c", "op-1", "terminated")
    assert await registry.take_ended("c", "op-1") is None


async def test_a_session_an_operator_ended_is_recorded_as_terminated(lxd, shared) -> None:  # noqa: F811
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    task = asyncio.create_task(proxy(browser).run())
    await wait_until(lambda: "wss://c/data" in lxd["sockets"], "the data socket")
    await get_session_registry().mark_ended("nuc2", "exec-1", "terminated")
    lxd["sockets"]["wss://c/data"].end()
    await task
    assert _ended(lxd) == "terminated"


async def test_a_mark_other_than_an_operators_kill_is_not_recorded(lxd, shared) -> None:  # noqa: F811
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    task = asyncio.create_task(proxy(browser).run())
    await wait_until(lambda: "wss://c/data" in lxd["sockets"], "the data socket")
    await get_session_registry().mark_ended("nuc2", "exec-1", "x" * 200)
    lxd["sockets"]["wss://c/data"].end()
    await task
    assert _ended(lxd) == "upstream_closed"


async def test_a_mark_does_not_rename_a_browser_that_left(lxd, shared) -> None:  # noqa: F811
    browser = FakeBrowser()
    browser.type_text(json.dumps({"width": 80, "height": 24, "binary": True}))
    task = asyncio.create_task(proxy(browser).run())
    await wait_until(lambda: "wss://c/data" in lxd["sockets"], "the data socket")
    await get_session_registry().mark_ended("nuc2", "exec-1", "terminated")
    browser.leave()
    await task
    assert _ended(lxd) == "client_closed"


def test_the_kill_routes_mark_what_they_end(monkeypatch, shared) -> None:
    from app.routers import console
    from tests.test_console_session_project_boundaries import PROJECT, INSTANCE, HOST, _install_service, _operation

    _install_service(monkeypatch, [_operation("op-a"), _operation("op-b")])
    monkeypatch.setattr(console, "verify_project_access", lambda host, project: PROJECT)

    one = asyncio.run(console.kill_active_session(INSTANCE, "op-a", host=HOST, project=PROJECT, _=None, _rbac=None))
    every = asyncio.run(console.kill_all_sessions(INSTANCE, host=HOST, project=PROJECT, _=None, _rbac=None))
    assert one.success and every.success

    registry = get_session_registry()
    assert asyncio.run(registry.take_ended(HOST, "op-a")) == "terminated"
    assert asyncio.run(registry.take_ended(HOST, "op-b")) == "terminated"


def test_a_kill_that_failed_leaves_no_mark(monkeypatch, shared) -> None:
    from app.routers import console
    from tests.test_console_session_project_boundaries import (
        PROJECT, INSTANCE, HOST, _install_service, _operation, _OperationEndpoint, _Response,
    )

    class StillRunning(_OperationEndpoint):
        def delete(self, **kwargs):
            self.delete_calls.append(kwargs)
            return _Response(403, {})

    rows = [_operation("op-a")]
    operations = _install_service(monkeypatch, rows)
    operations.endpoints["op-a"] = StillRunning(rows[0])
    monkeypatch.setattr(console, "verify_project_access", lambda host, project: PROJECT)
    monkeypatch.setattr(console, "_STOP_POLL_SECONDS", 0.01)
    monkeypatch.setattr(console, "_STOP_WAIT_SECONDS", 0.05)

    result = asyncio.run(console.kill_all_sessions(INSTANCE, host=HOST, project=PROJECT, _=None, _rbac=None))
    assert not result.success
    assert asyncio.run(get_session_registry().take_ended(HOST, "op-a")) is None
