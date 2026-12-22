"""A write on a cluster resource leaves one audit record, however it ends.

A refusal (403, 404, 409, 503) says who tried what and why it was stopped, so it is recorded like
a daemon failure. The record names the project that owns the target, and an organization only when
exactly one can own it.
"""

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
import requests
from fastapi import HTTPException

from app.services import write_audit
from app.services.instance_job_identity import InstanceJobOrganization
from app.services.write_audit import audited_write, current_write


@pytest.fixture
def records(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    seen: List[Dict[str, Any]] = []
    monkeypatch.setattr(write_audit.get_activity_logger(), "log_activity", lambda **kw: seen.append(kw))
    return seen


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    state = SimpleNamespace(answer=InstanceJobOrganization(7, "acme", "exact"), asked=[])

    async def resolve(_db: Any, *, cluster_id: str, project: str) -> InstanceJobOrganization:
        state.asked.append((cluster_id, project))
        if isinstance(state.answer, Exception):
            raise state.answer
        return state.answer

    monkeypatch.setattr(write_audit, "resolve_instance_job_organization", resolve)
    return state


def _handler(body: Any) -> Any:
    @audited_write("network.delete", "network", target="name", project="project")
    async def handler(name: str, host: str, project: Any = None, db: Any = None) -> str:
        return await body()

    return handler


async def _raises(exc: BaseException) -> None:
    raise exc


async def test_a_success_is_recorded_with_its_owner(records, owner) -> None:
    async def body() -> str:
        current_write().project = "web"
        current_write().succeeded(kind="bridge")
        return "ok"

    assert await _handler(body)("n1", "c1", project="asked") == "ok"
    (record,) = records
    assert (record["result"], record["target_project"], record["details"]) == ("success", "web", {"kind": "bridge"})
    assert (record["target_organization_id"], record["target_organization_resolution"]) == (7, "exact")
    assert owner.asked == [("c1", "web")]


@pytest.mark.parametrize(
    "status,code",
    [(400, "INVALID_REQUEST"), (403, "FORBIDDEN"), (404, "NOT_FOUND"), (409, "CONFLICT"),
     (412, "PreconditionFailed"), (503, "UNAVAILABLE"), (504, "LXD_TIMEOUT")],
)
async def test_a_refusal_is_recorded_by_its_status(records, owner, status, code) -> None:
    with pytest.raises(HTTPException):
        await _handler(lambda: _raises(HTTPException(status, "no")))("n1", "c1")
    (record,) = records
    assert (record["result"], record["error_code"], record["error_message"]) == ("failure", code, "no")
    # Access refused: the record must not reach whoever holds the target.
    assert record["target_project"] == (None if status == 403 else "default")


async def test_the_real_failure_is_recorded_and_not_its_answer(records, owner) -> None:
    async def body() -> None:
        failure = requests.exceptions.ConnectionError(
            "HTTPSConnectionPool(host='192.0.2.10', port=8443): Max retries exceeded"
        )
        current_write().failed(failure)
        raise HTTPException(503, "Could not reach c1") from failure

    with pytest.raises(HTTPException):
        await _handler(body)("n1", "c1")
    (record,) = records
    assert record["error_code"] == "UNREACHABLE"
    assert "192.0.2.10" not in record["error_message"]


async def test_a_cancelled_write_is_recorded_without_waiting_for_the_database(records, owner) -> None:
    with pytest.raises(asyncio.CancelledError):
        await _handler(lambda: _raises(asyncio.CancelledError()))("n1", "c1")
    (record,) = records
    assert record["error_code"] == write_audit.CANCELLED and owner.asked == []
    assert record["target_organization_resolution"] == "ambiguous"


async def test_a_write_that_landed_stays_a_success_when_its_answer_fails(records, owner) -> None:
    async def body() -> None:
        current_write().succeeded()
        raise RuntimeError("serialization")

    with pytest.raises(RuntimeError):
        await _handler(body)("n1", "c1")
    assert [record["result"] for record in records] == ["success"]


@pytest.mark.parametrize("answer", [InstanceJobOrganization(None, None, "ambiguous"), RuntimeError("db down")])
async def test_an_uncertain_owner_is_never_guessed(records, owner, answer) -> None:
    owner.answer = answer

    async def body() -> str:
        return "ok"

    assert await _handler(body)("n1", "c1") == "ok"
    (record,) = records
    assert record.get("target_organization_id") is None
    assert record["target_organization_resolution"] == "ambiguous"


def test_every_write_route_of_these_routers_is_audited() -> None:
    from app.routers import networks, profiles, storage_pools

    for module in (networks, profiles, storage_pools):
        for route in module.router.routes:
            if route.methods & {"POST", "PUT", "PATCH", "DELETE"}:
                assert getattr(route.endpoint, "__audited_action__", None), route.path
