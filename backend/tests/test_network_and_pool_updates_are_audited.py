"""A network or storage pool update leaves an activity row, the same as its create and delete.

Without one, a change to a bridge's subnet or a pool's configuration was invisible in the activity
log: the operator could see who created and deleted a network, but not who changed it. Failures
carry the same error codes as the delete routes (LXD_TIMEOUT, BUSY, UNREACHABLE, or the daemon's
refusal by type), so an alert written for one matches the other.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pylxd.exceptions import LXDAPIException

from app.core.blocking import BlockingPoolFull, BlockingTimeout
from tests._lxd_detail_fakes import HOST, SlowService, app, networks_router, storage_pools_router


class _Refusal(LXDAPIException):
    def __init__(self, message: str) -> None:  # noqa: D107 - pylxd's needs a response
        Exception.__init__(self, message)
        self.response = SimpleNamespace(status_code=400, json=lambda: {"error": message})

    def __str__(self) -> str:
        return self.args[0]


def _timeout() -> BlockingTimeout:
    return BlockingTimeout("qa.write", 1.0)


def _rows(mounted, action: str):
    return [row for row in mounted.state.calls["activity"] if row["action"] == action]


# --- network update ----------------------------------------------------------------------------


def _network_app(monkeypatch, outcome):
    module = networks_router(monkeypatch)
    mounted = app(monkeypatch, module, SlowService())

    async def lane(function, *args, host: str, label: str, **_kwargs):
        if label.startswith("resolve_network_update_owner"):
            return object(), "qa-project"
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(module, "_run_network_blocking", lane)
    monkeypatch.setattr(module, "verify_default_project_write", _allow_async)
    return mounted


async def _allow_async(*_args, **_kwargs) -> None:
    return None


def _put_network(mounted):
    return TestClient(mounted, raise_server_exceptions=False).put(
        "/networks/qa-net",
        params={"host": HOST, "project": "qa-project"},
        json={"description": "qa"},
    )


def test_a_network_update_is_audited_as_a_success(monkeypatch):
    mounted = _network_app(monkeypatch, None)

    response = _put_network(mounted)

    assert response.status_code == 200, response.text
    (row,) = _rows(mounted, "network.update")
    assert row["result"] == "success"
    assert row["target_id"] == "qa-net"
    assert row["target_host"] == HOST
    assert row["target_project"] == "qa-project"


@pytest.mark.parametrize(
    "outcome,status,code",
    [
        (_timeout(), 504, "LXD_TIMEOUT"),
        (BlockingPoolFull("qa.write", 1), 503, "BUSY"),
        (_Refusal("Invalid value for network ipv4.address"), 400, "_Refusal"),
    ],
    ids=["slow", "busy", "refused"],
)
def test_a_failed_network_update_is_audited_with_its_cause(monkeypatch, outcome, status, code):
    mounted = _network_app(monkeypatch, outcome)

    response = _put_network(mounted)

    assert response.status_code == status, response.text
    (row,) = _rows(mounted, "network.update")
    assert row["result"] == "failure"
    assert row["error_code"] == code
    assert row["target_project"] == "qa-project"


def test_a_network_delete_names_the_project_it_ran_in(monkeypatch):
    module = networks_router(monkeypatch)
    mounted = app(monkeypatch, module, SlowService())

    async def lane(function, *args, host: str, label: str, **_kwargs):
        if "scope" in label or "resolve" in label:
            return object(), "qa-project"
        return None

    monkeypatch.setattr(module, "_run_network_blocking", lane)
    monkeypatch.setattr(module, "verify_default_project_write", _allow_async)

    response = TestClient(mounted, raise_server_exceptions=False).delete(
        "/networks/qa-net", params={"host": HOST, "project": "qa-project"}
    )

    assert response.status_code == 200, response.text
    (row,) = _rows(mounted, "network.delete")
    assert row["target_project"] == "qa-project"


# --- network create ----------------------------------------------------------------------------
# A create that ran out of time may still land, and a shed one was asked for: both were answered
# without a row, because their 504 and 503 left through the HTTPException passthrough.


def _create_app(monkeypatch, outcome, *, resolve=None):
    module = networks_router(monkeypatch)
    mounted = app(monkeypatch, module, SlowService())

    async def lane(function, *args, host: str, label: str, **_kwargs):
        if label.startswith("resolve_network_owner"):
            if isinstance(resolve, BaseException):
                raise resolve
            return object(), {}, "qa-project"
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(module, "_run_network_blocking", lane)
    return mounted


def _post_network(mounted):
    return TestClient(mounted, raise_server_exceptions=False).post(
        "/networks",
        params={"host": HOST, "project": "qa-project"},
        json={"name": "qa-net", "type": "ovn", "config": {}, "description": "qa"},
    )


def test_a_network_create_names_the_project_it_ran_in(monkeypatch):
    created = {"name": "qa-net", "type": "ovn", "config": {}, "project": "qa-project", "managed": True}
    mounted = _create_app(monkeypatch, created)

    response = _post_network(mounted)

    assert response.status_code == 200, response.text
    (row,) = _rows(mounted, "network.create")
    assert row["result"] == "success"
    assert row["target_project"] == "qa-project"


@pytest.mark.parametrize(
    "outcome,resolve,status,code",
    [
        (_timeout(), None, 504, "LXD_TIMEOUT"),
        (BlockingPoolFull("qa.write", 1), None, 503, "BUSY"),
        (None, _timeout(), 504, "LXD_TIMEOUT"),
        (_Refusal("Network name already in use"), None, 409, "_Refusal"),
    ],
    ids=["slow", "busy", "slow-before-submit", "refused"],
)
def test_a_failed_network_create_is_audited_with_its_cause(monkeypatch, outcome, resolve, status, code):
    mounted = _create_app(monkeypatch, outcome, resolve=resolve)

    response = _post_network(mounted)

    assert response.status_code == status, response.text
    (row,) = _rows(mounted, "network.create")
    assert row["result"] == "failure"
    assert row["error_code"] == code


# --- storage pool update -----------------------------------------------------------------------


def _pool_app(monkeypatch, outcome):
    module = storage_pools_router(monkeypatch)
    mounted = app(monkeypatch, module, SlowService())

    async def lane(function, *args, host: str, label: str, **_kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(module, "_run_pool_blocking", lane)
    return mounted


def _put_pool(mounted):
    return TestClient(mounted, raise_server_exceptions=False).put(
        "/storage/pools/qa-pool", params={"host": HOST}, json={"description": "qa"}
    )


def test_a_pool_update_is_audited_as_a_success(monkeypatch):
    mounted = _pool_app(monkeypatch, None)

    response = _put_pool(mounted)

    assert response.status_code == 200, response.text
    (row,) = _rows(mounted, "storage.pool.update")
    assert row["result"] == "success"
    assert row["target_id"] == "qa-pool"
    assert row["target_host"] == HOST


@pytest.mark.parametrize(
    "outcome,status,code",
    [
        (_timeout(), 504, "LXD_TIMEOUT"),
        (BlockingPoolFull("qa.write", 1), 503, "BUSY"),
        (_Refusal("Invalid value for source"), 400, "_Refusal"),
    ],
    ids=["slow", "busy", "refused"],
)
def test_a_failed_pool_update_is_audited_with_its_cause(monkeypatch, outcome, status, code):
    mounted = _pool_app(monkeypatch, outcome)

    response = _put_pool(mounted)

    assert response.status_code == status, response.text
    (row,) = _rows(mounted, "storage.pool.update")
    assert row["result"] == "failure"
    assert row["error_code"] == code


def test_a_pool_update_to_an_unreachable_cluster_is_audited_as_unreachable(monkeypatch):
    from app.services.lxd.connection import LXDConnectionError

    mounted = _pool_app(monkeypatch, LXDConnectionError("Could not connect to qa-cluster"))

    response = _put_pool(mounted)

    assert response.status_code == 503, response.text
    (row,) = _rows(mounted, "storage.pool.update")
    assert row["error_code"] == "UNREACHABLE"
