"""Every raw-proxy call leaves exactly one audit record, whichever way it ends.

An integrator's call can end before anything is sent (no grant, a fence, the breaker, a full pool,
a cluster nobody can reach) or be cancelled while the daemon works on it. A missing record hides
the call from the audit index; a second one counts it twice.
"""

import asyncio
import threading
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException

from app.core.blocking import BlockingPoolFull, BlockingTimeout
from app.routers import integrations
from app.services import raw_proxy_audit
from app.services.lxd import health
from tests._raw_proxy_fakes import (  # noqa: F401
    CLUSTER_ID,
    WILDCARD,
    RecordingSession,
    _clean_breaker,
    call_raw_proxy,
    fence_calls,
    key,
)

NETWORKS = "/1.0/networks"


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    recorded: List[Dict[str, Any]] = []
    monkeypatch.setattr(integrations, "_audit_key_action", lambda api_key, **fields: recorded.append(fields))
    return recorded


@pytest.fixture
def cleared(monkeypatch: pytest.MonkeyPatch) -> List[bool]:
    calls: List[bool] = []
    real = integrations.get_cache_manager

    class _Manager:
        def __getattr__(self, name: str) -> Any:
            return getattr(real(), name)

        def invalidate_after_external_write(self) -> None:
            calls.append(True)

    monkeypatch.setattr(integrations, "get_cache_manager", lambda: _Manager())
    return calls


def _one(audits: List[Dict[str, Any]], result: str = "failure") -> Dict[str, Any]:
    assert [row["result"] for row in audits] == [result]
    return audits[0]


async def test_a_cluster_outside_the_grant_is_recorded(audits) -> None:
    refusal, session = await call_raw_proxy({**WILDCARD, "cluster_permissions": []}, "GET", NETWORKS)
    assert refusal.status_code == 403 and session.calls == []
    assert _one(audits)["details"]["refused"] == "forbidden"


async def test_a_project_outside_the_grant_is_recorded(audits) -> None:
    refusal, session = await call_raw_proxy(key(["tenant-a"]), "GET", NETWORKS, project="tenant-b")
    assert refusal.status_code == 403 and session.calls == []
    row = _one(audits)
    # The journal shows a row to whoever holds its project, so a refused one is only a detail.
    assert (row["cluster_id"], row["project"]) == (None, None)
    assert row["details"]["requested_project"] == "tenant-b"


async def test_a_fenced_project_is_recorded(audits, monkeypatch) -> None:
    async def fenced(**_kwargs: Any) -> None:
        raise HTTPException(status_code=409, detail="held by a migration")

    for name in [n for n in vars(integrations) if n.startswith("assert_") and "fence" in n]:
        monkeypatch.setattr(integrations, name, fenced)
    refusal, session = await call_raw_proxy(WILDCARD, "POST", NETWORKS, project="web", body={"name": "n1"})
    assert refusal.status_code == 409 and session.calls == []
    assert _one(audits)["details"]["refused"] == "conflict"


async def test_a_resting_cluster_is_recorded(audits) -> None:
    for _ in range(10):
        health.record_failure(CLUSTER_ID, "timed out")
    assert health.is_tripped(CLUSTER_ID)
    refusal, session = await call_raw_proxy(WILDCARD, "GET", NETWORKS)
    assert refusal.status_code == 503 and session.calls == []
    assert _one(audits)["details"]["refused"] == "unavailable"


@pytest.mark.parametrize("error", [BlockingTimeout("connect", 1.0), BlockingPoolFull("connect", 9)])
async def test_a_connect_that_does_not_finish_is_recorded(audits, monkeypatch, error) -> None:
    async def fail(*_args: Any, **_kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(integrations, "run_blocking", fail)
    answer, session = await call_raw_proxy(WILDCARD, "GET", NETWORKS)
    assert answer.status_code == 503 and session.calls == []
    _one(audits)


async def test_a_cluster_without_a_client_is_recorded(audits, monkeypatch) -> None:
    monkeypatch.setattr(
        "tests._raw_proxy_fakes.fake_service",
        lambda *_a: SimpleNamespace(
            connection_manager=SimpleNamespace(get_client=lambda _c: None),
            ensure_connection=lambda *_args, **_kwargs: False,
        ),
    )
    refusal, _ = await call_raw_proxy(WILDCARD, "GET", NETWORKS)
    assert refusal.status_code == 503
    assert _one(audits)["details"]["refused"] == "unavailable"


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_an_answered_call_is_recorded_once(audits, method) -> None:
    answer, _ = await call_raw_proxy(WILDCARD, method, NETWORKS, body={"name": "n1"} if method == "POST" else None)
    assert answer.status_code == 200
    _one(audits, "success")


@pytest.mark.parametrize("method,path", [("DELETE", "/1.0/certificates/../instances"), ("TRACE", NETWORKS)])
async def test_a_malformed_request_is_not_recorded(audits, method, path) -> None:
    refusal, _ = await call_raw_proxy(WILDCARD, method, path)
    assert refusal.status_code == 400 and audits == []


class HeldSession(RecordingSession):
    """Holds every call in its worker thread until the test releases it."""

    def __init__(self) -> None:
        super().__init__()
        self.arrived = threading.Event()
        self.release = threading.Event()

    def _answer(self, verb: str, url: str, **kwargs: Any) -> Any:
        self.arrived.set()
        assert self.release.wait(10)
        return super()._answer(verb, url, **kwargs)


async def _cancel_in_flight(session: HeldSession, method: str) -> None:
    body = {"name": "n1"} if method == "POST" else None
    call = asyncio.create_task(call_raw_proxy(WILDCARD, method, NETWORKS, body=body, session=session))
    assert await asyncio.to_thread(session.arrived.wait, 10)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call


async def test_a_write_cancelled_in_flight_is_recorded_and_clears_the_lists_once_it_lands(audits, cleared) -> None:
    session = HeldSession()
    try:
        await _cancel_in_flight(session, "POST")
        assert _one(audits)["error_message"] == "cancelled_in_flight"
        assert session.calls == [] and cleared == []
    finally:
        session.release.set()
    for _ in range(200):
        if cleared:
            break
        await asyncio.sleep(0.01)
    assert len(session.calls) == 1 and cleared == [True]
    _one(audits)


async def test_a_read_cancelled_in_flight_is_recorded_and_clears_nothing(audits, cleared) -> None:
    session = HeldSession()
    try:
        await _cancel_in_flight(session, "GET")
    finally:
        session.release.set()
    assert _one(audits)["error_message"] == "cancelled"
    await asyncio.sleep(0.1)
    assert cleared == []


async def test_a_call_cancelled_before_it_is_sent_is_recorded(audits, monkeypatch) -> None:
    waiting = asyncio.Event()

    async def hold(*_args: Any, **_kwargs: Any) -> None:
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(integrations, "run_blocking", hold)
    call = asyncio.create_task(call_raw_proxy(WILDCARD, "POST", NETWORKS, body={"name": "n1"}))
    await asyncio.wait_for(waiting.wait(), 5)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert _one(audits)["error_message"] == "cancelled"


def test_a_refusal_is_named_by_its_own_code_first() -> None:
    assert raw_proxy_audit.refusal_code(HTTPException(409, {"error": "cluster_busy"})) == "cluster_busy"
    assert raw_proxy_audit.refusal_code(HTTPException(418, "x")) == "http_418"
