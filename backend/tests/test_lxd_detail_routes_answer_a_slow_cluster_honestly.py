"""What the network, profile and storage pool routes answer when the cluster is slow or busy.

Their daemon calls run on bounded pools (core/blocking.py). A call past its wall clock raises
BlockingTimeout, a saturated pool BlockingPoolFull, and a slow or lost socket a requests transport
error. None of those is a missing resource (404) or a server fault (500): a read answers 504 or
503, and a write that may still land says so and clears the lists so the next read shows the truth.
A write route also holds its cluster lock until its worker has stopped, and a read never competes
with a write for the one write slot of a cluster.
"""

from __future__ import annotations

import asyncio
import time

import pytest
import requests.exceptions as requests_exc
import urllib3.exceptions as urllib3_exc
from fastapi.testclient import TestClient
from urllib3.exceptions import MaxRetryError

from app.core.blocking import BlockingPoolFull, BlockingTimeout, in_flight_for_key
from tests._lxd_detail_fakes import (
    HOST,
    SlowService,
    app,
    networks_router,
    profiles_router,
    storage_pools_router,
)


def _pooled_read_timeout() -> Exception:
    # The shape the pooled session produces: Retry(read=0) turns a read timeout into a
    # ConnectionError wrapping MaxRetryError (see test_a_slow_network_read_is_not_an_internal_error).
    return requests_exc.ConnectionError(
        MaxRetryError(None, f"https://{HOST}:8443/1.0", reason=urllib3_exc.ReadTimeoutError(None, "u", "t"))
    )


def _connect_refused() -> Exception:
    return requests_exc.ConnectionError(
        MaxRetryError(None, f"https://{HOST}:8443/1.0", reason=urllib3_exc.NewConnectionError(None, "refused"))
    )


def _timeout() -> BlockingTimeout:
    return BlockingTimeout("synthetic", 1.0)


def _client(monkeypatch, router, service=None):
    module = router(monkeypatch)
    mounted = app(monkeypatch, module, service or SlowService())
    return module, mounted, TestClient(mounted, raise_server_exceptions=False)


# --- reads -------------------------------------------------------------------------------------

READS = [
    (networks_router, "_run_network_read", "/networks/lxdbr0"),
    (networks_router, "_run_network_read", "/networks/lxdbr0/state"),
    (profiles_router, "run_peer_read", "/profiles/qa-profile"),
    (storage_pools_router, "_run_pool_read", "/storage/pools/qa-pool"),
    (storage_pools_router, "_run_pool_read", "/storage/pools/qa-pool/resources"),
]


@pytest.mark.parametrize("router,lane,path", READS, ids=[r[2] for r in READS])
@pytest.mark.parametrize(
    "error,status",
    [(_timeout(), 504), (BlockingPoolFull("synthetic", 4), 503)],
    ids=["wall-clock-timeout", "pool-saturated"],
)
def test_a_read_the_pool_did_not_finish_is_504_or_503_naming_the_host(
    monkeypatch, router, lane, path, error, status
):
    module, _mounted, client = _client(monkeypatch, router)

    async def unfinished(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(module, lane, unfinished)
    response = client.get(path, params={"host": HOST})

    assert response.status_code == status, response.text
    assert HOST in response.json()["detail"]


DETAIL_READS = [
    (profiles_router, "/profiles/qa-profile"),
    (storage_pools_router, "/storage/pools/qa-pool"),
    (storage_pools_router, "/storage/pools/qa-pool/resources"),
]


@pytest.mark.parametrize("router,path", DETAIL_READS, ids=[r[1] for r in DETAIL_READS])
@pytest.mark.parametrize(
    "error,status",
    [(_pooled_read_timeout(), 504), (requests_exc.ReadTimeout("t"), 504), (_connect_refused(), 503)],
    ids=["pooled-read-timeout", "bare-read-timeout", "connect-refused"],
)
def test_a_slow_or_lost_cluster_is_never_reported_as_a_missing_resource(
    monkeypatch, router, path, error, status
):
    service = SlowService()
    module, _mounted, client = _client(monkeypatch, router, service)

    def fail(*_args, **_kwargs):
        raise error

    if module.__name__.endswith("profiles"):
        monkeypatch.setattr(module, "read_profile_sync", fail)
    else:
        monkeypatch.setattr(service.client.storage_pools, "get", fail)

    response = client.get(path, params={"host": HOST})

    assert response.status_code == status, response.text


# --- network delete ----------------------------------------------------------------------------


def test_a_network_delete_past_its_wall_clock_says_it_may_still_land(monkeypatch):
    module, mounted, client = _client(monkeypatch, networks_router)
    real = module._run_network_blocking

    async def delete_times_out(function, *args, host, label):
        if label.startswith("network.delete.scope"):
            return await real(function, *args, host=host, label=label)
        raise _timeout()

    monkeypatch.setattr(module, "_run_network_blocking", delete_times_out)
    response = client.delete("/networks/qa-net", params={"host": HOST})

    assert response.status_code == 504, response.text
    assert "may still be applied" in response.json()["detail"]
    assert "networks" in mounted.state.calls["invalidated"]
    failure = mounted.state.calls["activity"][-1]
    assert (failure["action"], failure["result"], failure["error_code"]) == (
        "network.delete",
        "failure",
        "LXD_TIMEOUT",
    )


def test_a_network_delete_that_timed_out_before_sending_says_nothing_was_deleted(monkeypatch):
    module, mounted, client = _client(monkeypatch, networks_router)

    async def scope_times_out(*_args, **_kwargs):
        raise _timeout()

    monkeypatch.setattr(module, "_run_network_blocking", scope_times_out)
    response = client.delete("/networks/qa-net", params={"host": HOST})

    assert response.status_code == 504, response.text
    assert "nothing was deleted" in response.json()["detail"]
    assert mounted.state.calls["invalidated"] == []


def test_a_network_delete_waits_on_the_operation_in_the_networks_project(monkeypatch):
    module, _mounted, client = _client(monkeypatch, networks_router)
    waits = []
    monkeypatch.setattr(
        module, "wait_for_lxd_operation", lambda client, response, **kwargs: waits.append(kwargs)
    )

    response = client.delete("/networks/qa-net", params={"host": HOST, "project": "qa-tenant"})

    assert response.status_code == 200, response.text
    assert waits and waits[0]["project"] == "qa-tenant"


def test_a_saturated_network_delete_is_a_503_and_is_audited(monkeypatch):
    module, mounted, client = _client(monkeypatch, networks_router)

    async def busy(*_args, **_kwargs):
        raise BlockingPoolFull("synthetic", 1)

    monkeypatch.setattr(module, "_run_network_blocking", busy)
    response = client.delete("/networks/qa-net", params={"host": HOST})

    assert response.status_code == 503, response.text
    assert mounted.state.calls["activity"][-1]["result"] == "failure"


# --- profile delete ----------------------------------------------------------------------------


def test_a_profile_delete_past_its_wall_clock_is_503_audited_and_clears_the_list(monkeypatch):
    module, mounted, client = _client(monkeypatch, profiles_router)
    real = module._run_profile_blocking

    async def delete_times_out(function, *args, host, label, timeout, **kwargs):
        if label == "delete":
            raise _timeout()
        return await real(function, *args, host=host, label=label, timeout=timeout, **kwargs)

    monkeypatch.setattr(module, "_run_profile_blocking", delete_times_out)
    response = client.delete("/profiles/qa-profile", params={"host": HOST})

    # The sibling create and update routes answer the same 503 for an unconfirmed outcome.
    assert response.status_code == 503, response.text
    assert "not confirmed" in response.json()["detail"]
    assert "profiles" in mounted.state.calls["invalidated"]
    failure = mounted.state.calls["activity"][-1]
    assert (failure["action"], failure["result"], failure["error_code"]) == (
        "profile.delete",
        "failure",
        "LXD_TIMEOUT",
    )


# --- storage pool writes -----------------------------------------------------------------------

POOL_WRITES = [
    ("POST", "/storage/pools", {"name": "qa-pool", "driver": "dir", "config": {}}, "storage.pool.create"),
    ("PUT", "/storage/pools/qa-pool", {"description": "qa"}, None),
    ("DELETE", "/storage/pools/qa-pool", None, "storage.pool.delete"),
]


@pytest.mark.parametrize("method,path,body,action", POOL_WRITES, ids=[w[0] for w in POOL_WRITES])
def test_a_pool_write_past_its_wall_clock_says_it_may_still_land(monkeypatch, method, path, body, action):
    module, mounted, client = _client(monkeypatch, storage_pools_router)
    real = module._run_pool_blocking

    async def write_times_out(function, *args, host, label, timeout=module.POOL_WRITE_WALL_SECONDS):
        if ".scope[" in label:
            return await real(function, *args, host=host, label=label, timeout=timeout)
        raise _timeout()

    monkeypatch.setattr(module, "_run_pool_blocking", write_times_out)
    response = client.request(method, path, params={"host": HOST}, json=body)

    assert response.status_code == 504, response.text
    assert "may still be applied" in response.json()["detail"]
    assert "storage_pools" in mounted.state.calls["invalidated"]
    if action:
        failure = mounted.state.calls["activity"][-1]
        assert (failure["action"], failure["result"]) == (action, "failure")


def test_a_pool_create_that_timed_out_before_sending_says_so(monkeypatch):
    module, mounted, client = _client(monkeypatch, storage_pools_router)

    async def scope_times_out(*_args, **_kwargs):
        raise _timeout()

    monkeypatch.setattr(module, "_run_pool_blocking", scope_times_out)
    response = client.post(
        "/storage/pools", params={"host": HOST}, json={"name": "qa-pool", "driver": "dir", "config": {}}
    )

    assert response.status_code == 504, response.text
    assert "may still be applied" not in response.json()["detail"]
    assert mounted.state.calls["invalidated"] == []


@pytest.mark.parametrize("method,path,body,action", POOL_WRITES, ids=[w[0] for w in POOL_WRITES])
def test_a_pool_write_whose_answer_timed_out_is_504_not_500(monkeypatch, method, path, body, action):
    service = SlowService()
    module, mounted, client = _client(monkeypatch, storage_pools_router, service)

    def slow_answer(*_args, **_kwargs):
        raise _pooled_read_timeout()

    # Every pool write goes through these two daemon calls.
    monkeypatch.setattr(service.client.storage_pools, "get", slow_answer)
    monkeypatch.setattr(service.client.storage_pools, "create", slow_answer)
    response = client.request(method, path, params={"host": HOST}, json=body)

    assert response.status_code == 504, response.text
    assert "may still be applied" in response.json()["detail"]
    assert "storage_pools" in mounted.state.calls["invalidated"]


def test_a_saturated_pool_delete_is_503_and_does_not_claim_it_may_land(monkeypatch):
    module, _mounted, client = _client(monkeypatch, storage_pools_router)

    async def busy(*_args, **_kwargs):
        raise BlockingPoolFull("synthetic", 1)

    monkeypatch.setattr(module, "_run_pool_blocking", busy)
    response = client.delete("/storage/pools/qa-pool", params={"host": HOST})

    assert response.status_code == 503, response.text
    assert "may still be applied" not in response.json()["detail"]


# --- lanes and locks ---------------------------------------------------------------------------


async def test_a_pool_write_past_its_wall_clock_answers_once_its_worker_has_stopped():
    from app.routers import storage_pools

    def write():
        time.sleep(0.3)
        return "landed"

    started = time.monotonic()
    answer = await storage_pools._run_pool_blocking(write, host="qa-drain", label="qa", timeout=0.05)

    # The lock is held until here, and by then the outcome is known: it is the answer.
    assert answer == "landed"
    assert time.monotonic() - started >= 0.25, "the lock would be released while the write runs"
    assert in_flight_for_key(storage_pools._write_executor, "qa-drain") == 0


@pytest.mark.parametrize(
    "module_name,write_lane,read_lane",
    [
        ("networks", "_run_network_blocking", "_run_network_read"),
        ("storage_pools", "_run_pool_blocking", "_run_pool_read"),
    ],
)
async def test_a_running_write_neither_sheds_a_read_nor_admits_a_second_write(
    module_name, write_lane, read_lane
):
    import importlib

    module = importlib.import_module(f"app.routers.{module_name}")
    host = f"qa-lanes-{module_name}"
    write = asyncio.create_task(
        getattr(module, write_lane)(time.sleep, 0.4, host=host, label="qa.write")
    )
    await asyncio.sleep(0.1)

    assert await getattr(module, read_lane)(lambda: "read", host=host, label="qa.read") == "read"
    with pytest.raises(BlockingPoolFull):
        await getattr(module, write_lane)(lambda: None, host=host, label="qa.second-write")
    await write
