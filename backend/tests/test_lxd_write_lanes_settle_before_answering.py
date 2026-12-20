"""A daemon write answers with what really happened, and a read never takes a write's thread.

A write lane (one write per cluster, under the cluster-configuration lock) waits for its worker to
stop before it answers, because the lock must outlive the write. Once it has waited, the outcome
is known: a write that finished after its wall clock answers with its real result, and one that
failed answers with its real error. A 504 that says "may still be applied" when the dashboard
already knows it landed, or a refusal turned into a timeout, sends the operator to retry a change
that is done or to wait for one that never happened.

The wait itself must hold under both kinds of cancellation: asyncio's (delivered once) and
anyio's (Starlette's middleware; delivered again on every loop tick), without spinning the loop.

Reads run on a pool of their own, so a burst of slow reads, which any Tenant can cause, never
queues or sheds a Partner's or Administrator's write.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import anyio
import pytest
from fastapi.testclient import TestClient
from pylxd.exceptions import LXDAPIException

from app.core import blocking
from app.core.blocking import BlockingPoolFull, drain_key
from tests._lxd_detail_fakes import HOST, SlowService, app, networks_router, profiles_router, storage_pools_router


class _DaemonError(LXDAPIException):
    """An LXDAPIException without a live response object."""

    def __init__(self, message: str) -> None:  # noqa: D107 - pylxd's needs a response
        Exception.__init__(self, message)
        self.message = message

    def __str__(self) -> str:
        return self.message


# --- the drain -------------------------------------------------------------------------------


def _busy_for(monkeypatch, seconds: float) -> dict:
    """in_flight_for_key reports one call in flight for `seconds`, and counts how often it is asked."""
    seen = {"asked": 0}
    until = time.monotonic() + seconds

    def in_flight_for_key(_executor, _key):
        seen["asked"] += 1
        return 1 if time.monotonic() < until else 0

    monkeypatch.setattr(blocking, "in_flight_for_key", in_flight_for_key)
    return seen


async def test_the_drain_does_not_spin_the_loop_under_an_anyio_cancel(monkeypatch):
    seen = _busy_for(monkeypatch, 0.3)
    executor = ThreadPoolExecutor(max_workers=1)
    started = time.monotonic()

    async def drained() -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await drain_key(executor, "qa")

    async with anyio.create_task_group() as group:
        group.start_soon(drained)
        await asyncio.sleep(0.01)
        group.cancel_scope.cancel()

    assert time.monotonic() - started >= 0.25, "the drain returned while the worker still ran"
    # A 50 ms poll asks about six times in 0.3 s; a loop re-cancelled every tick asks thousands.
    assert seen["asked"] < 50, seen


async def test_a_cancel_during_the_drain_is_raised_once_the_worker_has_stopped(monkeypatch):
    _busy_for(monkeypatch, 0.3)
    executor = ThreadPoolExecutor(max_workers=1)
    started = time.monotonic()
    task = asyncio.ensure_future(drain_key(executor, "qa"))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started >= 0.25


# --- the outcome of a write that ran past its wall clock -------------------------------------


async def _write_lane(fn, *, timeout: float, executor: ThreadPoolExecutor, key: str):
    """The shape every write lane has: one write per peer, settled before it answers."""
    try:
        return await blocking.run_blocking(
            fn, timeout=timeout, label="qa.write", executor=executor, max_in_flight=2,
            concurrency_key=key, max_in_flight_per_key=1,
        )
    except blocking.BlockingTimeout as exc:
        return await blocking.settle_late_write(exc, executor, key)
    except asyncio.CancelledError:
        await drain_key(executor, key)
        raise


def _late(result=None, error: Exception | None = None, seconds: float = 0.3):
    def write():
        time.sleep(seconds)
        if error is not None:
            raise error
        return result

    return write


async def test_a_write_past_its_wall_clock_answers_with_its_real_result():
    executor = ThreadPoolExecutor(max_workers=2)
    started = time.monotonic()

    landed = await _write_lane(_late(result="landed"), timeout=0.05, executor=executor, key="qa-late")

    assert landed == "landed"
    assert time.monotonic() - started >= 0.25
    assert blocking.in_flight_for_key(executor, "qa-late") == 0


async def test_a_write_past_its_wall_clock_answers_with_its_real_failure():
    executor = ThreadPoolExecutor(max_workers=2)

    with pytest.raises(ValueError, match="refused"):
        await _write_lane(_late(error=ValueError("refused")), timeout=0.05, executor=executor, key="qa-late-failure")


async def test_an_unknown_outcome_still_answers_with_the_timeout():
    executor = ThreadPoolExecutor(max_workers=1)

    with pytest.raises(blocking.BlockingTimeout):
        await blocking.settle_late_write(blocking.BlockingTimeout("qa.write", 0.05), executor, "qa-unknown")


async def test_a_cancelled_write_holds_its_caller_until_the_worker_has_stopped():
    executor = ThreadPoolExecutor(max_workers=2)
    started = time.monotonic()
    task = asyncio.ensure_future(_write_lane(_late(result="landed"), timeout=5, executor=executor, key="qa-cancel"))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - started >= 0.25


async def test_a_thread_run_to_completion_outlives_its_cancelled_caller():
    ended = {}

    def write():
        time.sleep(0.3)
        ended["at"] = time.monotonic()

    task = asyncio.ensure_future(blocking.run_to_completion(write))
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert "at" in ended and time.monotonic() >= ended["at"], "the caller left while the write ran"


# --- reads never take a write's thread -------------------------------------------------------

LANES = [
    ("networks", "_run_network_read", "_run_network_blocking", {}),
    ("storage_pools", "_run_pool_read", "_run_pool_blocking", {}),
    ("profiles", "_run_profile_read", "_run_profile_blocking", {"timeout": 5}),
]


@pytest.mark.parametrize("module_name,read_lane,write_lane,extra", LANES, ids=[lane[0] for lane in LANES])
async def test_a_burst_of_slow_reads_neither_queues_nor_sheds_a_write(module_name, read_lane, write_lane, extra):
    module = importlib.import_module(f"app.routers.{module_name}")
    read = getattr(module, read_lane)
    reads = [
        asyncio.ensure_future(read(time.sleep, 0.6, host=f"qa-slow-{index % 2}", label="qa.read"))
        for index in range(5)
    ]
    await asyncio.sleep(0.1)
    started = time.monotonic()

    answer = await getattr(module, write_lane)(lambda: "written", host="qa-other", label="qa.write", **extra)

    assert answer == "written"
    assert time.monotonic() - started < 0.3, "the write waited behind the reads"
    await asyncio.gather(*reads)


# --- detail reads keep the daemon's real answer ----------------------------------------------

DETAIL = [
    (profiles_router, "/profiles/qa-profile"),
    (storage_pools_router, "/storage/pools/qa-pool"),
    (storage_pools_router, "/storage/pools/qa-pool/resources"),
]


def _client(monkeypatch, router, service):
    module = router(monkeypatch)
    return module, TestClient(app(monkeypatch, module, service), raise_server_exceptions=False)


@pytest.mark.parametrize("router,path", DETAIL, ids=[d[1] for d in DETAIL])
def test_a_daemon_fault_on_a_detail_read_is_not_a_missing_resource(monkeypatch, router, path):
    service = SlowService()
    module, client = _client(monkeypatch, router, service)

    def fault(*_args, **_kwargs):
        raise _DaemonError("Failed to begin transaction: database is locked")

    if module.__name__.endswith("profiles"):
        monkeypatch.setattr(module, "read_profile_sync", fault)
    else:
        monkeypatch.setattr(service.client.storage_pools, "get", fault)

    response = client.get(path, params={"host": HOST})

    assert response.status_code != 404, response.text
    assert response.status_code < 500 or response.status_code in (502, 503, 504), response.text


@pytest.mark.parametrize("router,path", DETAIL, ids=[d[1] for d in DETAIL])
def test_a_daemon_not_found_on_a_detail_read_is_still_404(monkeypatch, router, path):
    service = SlowService()
    module, client = _client(monkeypatch, router, service)

    def missing(*_args, **_kwargs):
        raise _DaemonError("not found")

    if module.__name__.endswith("profiles"):
        monkeypatch.setattr(module, "read_profile_sync", missing)
    else:
        monkeypatch.setattr(service.client.storage_pools, "get", missing)

    assert client.get(path, params={"host": HOST}).status_code == 404


@pytest.mark.parametrize("router,path", DETAIL, ids=[d[1] for d in DETAIL])
def test_an_unexpected_fault_on_a_detail_read_is_a_500_not_a_404(monkeypatch, router, path):
    service = SlowService()
    module, client = _client(monkeypatch, router, service)

    def bug(*_args, **_kwargs):
        raise KeyError("metadata")

    if module.__name__.endswith("profiles"):
        monkeypatch.setattr(module, "read_profile_sync", bug)
    else:
        monkeypatch.setattr(service.client.storage_pools, "get", bug)

    assert client.get(path, params={"host": HOST}).status_code == 500


# --- pool writes: an unreachable cluster, and the audit codes --------------------------------

POOL_WRITES = [
    ("POST", "/storage/pools", {"name": "qa-pool", "driver": "dir", "config": {}}),
    ("PUT", "/storage/pools/qa-pool", {"description": "qa"}),
    ("DELETE", "/storage/pools/qa-pool", None),
]


@pytest.mark.parametrize("method,path,body", POOL_WRITES, ids=[w[0] for w in POOL_WRITES])
def test_a_pool_write_to_an_unreachable_cluster_is_503_not_500(monkeypatch, method, path, body):
    from app.services.lxd_service import LXDConnectionError

    service = SlowService()
    _module, client = _client(monkeypatch, storage_pools_router, service)

    def unreachable(_host):
        raise LXDConnectionError(f"Could not connect to {HOST}")

    monkeypatch.setattr(service, "get_client_with_reconnect", unreachable)
    response = client.request(method, path, params={"host": HOST}, json=body)

    assert response.status_code == 503, response.text


def test_a_shed_profile_write_says_nothing_was_changed(monkeypatch):
    module = profiles_router(monkeypatch)
    mounted = app(monkeypatch, module, SlowService())

    async def busy(*_args, **_kwargs):
        raise BlockingPoolFull("synthetic", 5)

    monkeypatch.setattr(module, "_run_profile_blocking", busy)
    response = TestClient(mounted, raise_server_exceptions=False).delete(
        "/profiles/qa-profile", params={"host": HOST}
    )

    assert response.status_code == 503, response.text
    assert "not confirmed" not in response.json()["detail"]
    assert mounted.state.calls["activity"][-1]["error_code"] == "BUSY"


def test_a_slow_capability_read_is_a_504(monkeypatch):
    import requests.exceptions as requests_exc

    service = SlowService()
    module, client = _client(monkeypatch, networks_router, service)
    monkeypatch.setattr(
        module, "network_capabilities", lambda client: (_ for _ in ()).throw(requests_exc.ReadTimeout("slow"))
    )

    response = client.get("/networks/creation/capabilities", params={"host": HOST})

    assert response.status_code == 504, response.text


# --- the NIC write outlives a cancelled request inside its migration guard -------------------


async def test_a_cancelled_nic_write_keeps_the_migration_guard_until_the_write_ends(monkeypatch):
    from app.routers import instances

    events = []

    @contextlib.asynccontextmanager
    async def guard(**_kwargs):
        events.append("guard:enter")
        try:
            yield
        finally:
            events.append("guard:exit")

    def write(*_args):
        time.sleep(0.3)
        events.append("write:end")
        return {}

    async def client_for(*_args, **_kwargs):
        return object()

    monkeypatch.setattr(instances, "guard_instance_mutation", guard)
    monkeypatch.setattr(instances, "client_for", client_for)
    monkeypatch.setattr(instances, "require_client", lambda client, host: client)
    monkeypatch.setattr(instances, "verify_cluster_access", lambda host: None)
    monkeypatch.setattr(instances, "project_is_visible", lambda host, project: True)
    monkeypatch.setattr(instances, "get_settings", lambda: SimpleNamespace(tenant_perm_enforcement_enabled=False))
    monkeypatch.setattr(instances, "_read_instance_device", lambda *a: ({"network": "br0"}, False))
    monkeypatch.setattr(instances, "check_address_for_network", lambda *a: None)
    monkeypatch.setattr(instances, "set_nic_address_sync", write)

    task = asyncio.ensure_future(
        instances.set_instance_nic_address(
            "qa-nic",
            "eth0",
            instances.NicAddressRequest(host=HOST, project="default", ipv4_address="10.0.0.5"),
            lxd_service=object(),
            _=None,
            _rbac=None,
        )
    )
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert events == ["guard:enter", "write:end", "guard:exit"], events


def test_threads_are_not_leaked_by_this_module():
    # The read pool is module level and bounded; a test that leaves workers behind shows here.
    assert threading.active_count() < 200


# --- the log: a daemon refusal or a slow cluster is not a server fault ----------------------

def _server_errors(caplog, module):
    return [r.getMessage() for r in caplog.records if r.name == module.__name__ and r.levelno >= logging.ERROR]


NOT_FOUND_READS = DETAIL + [
    (networks_router, "/networks/qa-net"),
    (networks_router, "/networks/qa-net/state"),
]


@pytest.mark.parametrize("router,path", NOT_FOUND_READS, ids=[d[1] for d in NOT_FOUND_READS])
def test_a_missing_resource_is_not_logged_as_a_server_error(monkeypatch, caplog, router, path):
    service = SlowService()
    module, client = _client(monkeypatch, router, service)

    def missing(*_args, **_kwargs):
        raise _DaemonError("not found")

    if module.__name__.endswith("profiles"):
        monkeypatch.setattr(module, "read_profile_sync", missing)
    elif module.__name__.endswith("networks"):
        node = service.client.api.networks["qa-net"]
        monkeypatch.setattr(node, "get", missing)
        node.state = SimpleNamespace(get=missing)
    else:
        monkeypatch.setattr(service.client.storage_pools, "get", missing)
    caplog.set_level(logging.INFO)

    assert client.get(path, params={"host": HOST}).status_code == 404
    assert not _server_errors(caplog, module)


def test_a_profile_delete_cut_in_transit_is_a_warning_not_an_error(monkeypatch, caplog):
    import requests.exceptions as requests_exc

    module = profiles_router(monkeypatch)
    client = TestClient(app(monkeypatch, module, SlowService()), raise_server_exceptions=False)
    monkeypatch.setattr(module, "read_profile_sync", lambda *_a, **_k: ({"used_by": []}, "etag"))

    def cut(*_args, **_kwargs):
        raise requests_exc.ConnectionError("Read timed out")

    monkeypatch.setattr(module, "delete_profile_sync", cut)
    caplog.set_level(logging.INFO)

    response = client.delete("/profiles/qa-profile", params={"host": HOST})

    assert response.status_code in (503, 504), response.text
    assert not _server_errors(caplog, module)
    assert any(r.levelno == logging.WARNING and r.name == module.__name__ for r in caplog.records)
