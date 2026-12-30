"""`GET /clusters` must cost about one row, not the sum of its rows, and never re-dial a dead one.

Every list row probes its cluster: a pooled-client revalidation, a Vault read and, for a cluster
with no live connection, a TLS connect. Those calls block, so rows are built in worker threads side
by side; inline on the loop thread a handful of offline clusters would serialize their timeouts.

A cluster this worker has seen fail is not re-dialed on a plain read: the background healer retries
dead clusters and clears the verdict on success, so the list reports the verdict. Refresh
(fresh=true) is the operator asking for a real recheck, and that one still forces it.
"""

import threading
from types import SimpleNamespace
from typing import Any, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.cluster_status import ClusterStatus
from app.models.schemas import ClusterInfo
from app.services.lxd import health
from app.services.lxd_cert_manager import ConnectionProbe

LIVE = "qa-list-live"
DEAD = "qa-list-dead"


class _CertManager:
    clusters_path = "secret/data/clusters"
    ids: List[str] = [LIVE, DEAD]

    def list_clusters(self, use_cache: bool = True) -> List[str]:
        return list(self.ids)

    def get_cluster_info(self, cluster_id: str, include_cert_content: bool = False) -> dict:
        return {
            "metadata": {"endpoint": f"https://{cluster_id}:8443", "display_name": f"{cluster_id} display"},
            "certificate": {"has_certificate": True, "common_name": "orcastra"},
        }

    def get_cluster_certificate(self, cluster_id: str) -> dict:
        return {"client.crt": "crt", "client.key": "key"}

    def probe_connection(self, cluster_id: str, use_breaker: bool = True) -> ConnectionProbe:
        return ConnectionProbe(False, False, "Cannot connect to LXD endpoint.")


class _ConnectionManager:
    def __init__(self) -> None:
        self.connects: List[str] = []
        self.revalidated: List[str] = []

    def get_cached_client(self, cluster_id: str) -> Any:
        return self.get_client(cluster_id) if cluster_id == LIVE else None

    def get_client(self, cluster_id: str, *args: Any, **kwargs: Any) -> Any:
        if cluster_id != LIVE:
            # The real one auto-reconnects from cached credentials here: a dial of its own.
            self.revalidated.append(cluster_id)
            return None
        return SimpleNamespace(
            host_info={"auth": "trusted", "api_extensions": [], "environment": {"server": "lxd"}}
        )

    def connect_with_vault_cert(self, cluster_id: str, **kwargs: Any) -> Any:
        self.connects.append(cluster_id)
        raise ConnectionError("connect failed: ClientConnectionFailed")


@pytest.fixture
def connections() -> _ConnectionManager:
    return _ConnectionManager()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, connections: _ConnectionManager) -> TestClient:
    import app.services.lxd_service as lxd_service_module
    from app.core.org_scope import org_scope_dependency
    from app.core.rbac import get_current_user
    from app.routers import cluster_registration as module

    monkeypatch.setattr(
        lxd_service_module, "get_lxd_service", lambda: SimpleNamespace(connection_manager=connections)
    )
    monkeypatch.setattr(module, "apply_cluster_filter", lambda ids: ids)
    monkeypatch.setattr("app.core.cache.get_cache_manager", lambda: None)
    health.clear(LIVE)
    health.clear(DEAD)

    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[module.get_cert_manager] = _CertManager
    app.dependency_overrides[get_current_user] = lambda: None
    app.dependency_overrides[org_scope_dependency] = lambda: None
    yield TestClient(app, raise_server_exceptions=False)
    health.clear(LIVE)
    health.clear(DEAD)


def _rows(client: TestClient, path: str = "/clusters") -> dict:
    response = client.get(path)
    assert response.status_code == 200, response.text
    return {row["cluster_id"]: row for row in response.json()["clusters"]}


def test_rows_are_built_side_by_side_off_the_event_loop(client, monkeypatch) -> None:
    from app.routers import cluster_registration as module

    loop_thread = threading.get_ident()
    threads: List[int] = []
    monkeypatch.setattr(_CertManager, "ids", [f"qa-row-{n}" for n in range(6)])
    # A barrier, not a stopwatch: six rows meet only if all six run at once. One after another,
    # the first waits alone and the barrier breaks. A duration bound also fails when a busy
    # runner is slow, although the rows ran side by side.
    together = threading.Barrier(6, timeout=10)
    broken: List[str] = []

    def slow_row(cluster_id: str, cert_manager: Any, *, force: bool = False, records: Any = None) -> ClusterInfo:
        threads.append(threading.get_ident())
        try:
            together.wait()
        except threading.BrokenBarrierError:
            broken.append(cluster_id)
        return ClusterInfo(
            cluster_id=cluster_id,
            display_name=cluster_id,
            endpoint="https://host:8443",
            status=ClusterStatus.OFFLINE,
            has_certificate=True,
        )

    monkeypatch.setattr(module, "_cluster_info_blocking", slow_row)

    rows = _rows(client)

    assert len(rows) == 6
    assert broken == [], f"rows ran one after another: {broken}"
    assert loop_thread not in threads


def _lapse(cluster_id: str) -> None:
    """Age the trip past its TTL, as it is between two healer retries of a dead cluster."""
    with health._lock:
        failed_at, reason, kind = health._failed[cluster_id]
        health._failed[cluster_id] = (failed_at - health.DEFAULT_TTL - 1, reason, kind)
    assert not health.is_tripped(cluster_id)


@pytest.mark.parametrize("lapsed", [False, True], ids=["tripped", "trip-lapsed"])
def test_a_plain_read_takes_the_breaker_verdict_without_dialing(client, connections, lapsed) -> None:
    health.record_failure(DEAD, "connect failed: ClientConnectionFailed")
    if lapsed:
        _lapse(DEAD)

    rows = _rows(client)

    assert connections.connects == []
    assert connections.revalidated == []
    assert rows[DEAD]["status"] == ClusterStatus.OFFLINE.value
    # The breaker's raw reason stays in the logs; the row carries the curated sentence.
    assert rows[DEAD]["error_message"] == "Cluster did not answer."
    assert rows[DEAD]["endpoint"] == f"https://{DEAD}:8443"
    assert rows[LIVE]["status"] == ClusterStatus.ONLINE.value


@pytest.mark.parametrize("lapsed", [False, True], ids=["tripped", "trip-lapsed"])
def test_a_refused_certificate_stays_pending_trust_from_the_breaker(client, connections, lapsed) -> None:
    health.record_failure(DEAD, "certificate not trusted", kind=health.KIND_UNAUTHORIZED)
    if lapsed:
        _lapse(DEAD)

    rows = _rows(client)

    assert connections.connects == []
    assert rows[DEAD]["status"] == ClusterStatus.NOT_AUTHORIZED.value
    assert "rejected our certificate" in rows[DEAD]["error_message"]


def test_refresh_still_forces_a_real_recheck(client, connections) -> None:
    health.record_failure(DEAD, "connect failed: ClientConnectionFailed")

    rows = _rows(client, "/clusters?fresh=true")

    assert connections.revalidated == [DEAD]
    assert connections.connects == [DEAD]
    assert rows[DEAD]["status"] == ClusterStatus.OFFLINE.value


def test_a_cluster_this_worker_never_saw_fail_is_still_dialed_once(client, connections) -> None:
    rows = _rows(client)

    assert connections.connects == [DEAD]
    assert rows[DEAD]["status"] == ClusterStatus.OFFLINE.value


class _Cache:
    def __init__(self) -> None:
        self.entries: dict = {}
        self.writes: List[Any] = []

    def get(self, namespace: str, key: str) -> Any:
        return self.entries.get(key)

    def set(self, namespace: str, key: str, value: Any, ttl: int = 0) -> None:
        self.entries[key] = value
        self.writes.append((value, ttl))


@pytest.fixture
def cache(monkeypatch: pytest.MonkeyPatch) -> _Cache:
    from app.routers import cluster_registration as module

    held = _Cache()
    monkeypatch.setattr("app.core.cache.get_cache_manager", lambda: held)
    monkeypatch.setattr(module, "get_resource_list_generation", lambda *_args, **_kwargs: 1)
    return held


@pytest.fixture
def silent(monkeypatch: pytest.MonkeyPatch, connections: _ConnectionManager) -> threading.Event:
    """DEAD accepts the connection and never answers until the event is set."""
    from app.routers import cluster_registration as module
    from app.services.lxd import fanout

    monkeypatch.setattr(fanout, "_late", type(fanout._late)())
    release = threading.Event()

    def connect(cluster_id: str, **kwargs: Any) -> Any:
        release.wait(10)
        raise ConnectionError("read timed out")

    monkeypatch.setattr(connections, "connect_with_vault_cert", connect)
    monkeypatch.setattr(module, "_CLUSTER_ROW_TIMEOUT_SECONDS", 0.3)
    yield release
    release.set()


def test_the_wall_is_short_enough_for_a_page(client) -> None:
    from app.routers import cluster_registration as module

    assert module._CLUSTER_ROW_TIMEOUT_SECONDS <= 8
    assert module._CLUSTER_DETAIL_PROBE_SECONDS <= 15


def test_a_silent_cluster_keeps_its_registered_name_and_address(client, silent, cache) -> None:
    """The answer leaves while the check is still running: its thread is released only after."""
    body = client.get("/clusters").json()

    assert not silent.is_set()
    rows = {row["cluster_id"]: row for row in body["clusters"]}
    assert body["late_nodes"] == [DEAD]
    assert rows[DEAD]["display_name"] == f"{DEAD} display"
    assert rows[DEAD]["endpoint"] == f"https://{DEAD}:8443"
    assert rows[DEAD]["status"] == ClusterStatus.PENDING.value, "slow is not a fault"
    assert "slow to answer" in rows[DEAD]["error_message"]
    assert rows[LIVE]["status"] == ClusterStatus.ONLINE.value


def test_a_list_waiting_on_a_cluster_is_kept_for_seconds_only(client, silent, cache) -> None:
    from app.services.lxd.fanout import LATE_FRESH_SECONDS

    client.get("/clusters")

    assert [envelope["s"] for envelope, _ttl in cache.writes] == [LATE_FRESH_SECONDS]


def test_the_late_status_fills_in_without_another_dial(monkeypatch, silent, cache, connections) -> None:
    """The check that outlived the answer ends, and the rebuilt list carries its verdict."""
    import asyncio

    from app.core import swr
    from app.routers import cluster_registration as module

    import app.services.lxd_service as lxd_service_module

    monkeypatch.setattr(
        lxd_service_module, "get_lxd_service", lambda: SimpleNamespace(connection_manager=connections)
    )
    monkeypatch.setattr(module, "apply_cluster_filter", lambda ids: ids)
    dials: List[str] = []
    waiting = connections.connect_with_vault_cert

    def connect(cluster_id: str, **kwargs: Any) -> Any:
        dials.append(cluster_id)
        return waiting(cluster_id, **kwargs)

    monkeypatch.setattr(connections, "connect_with_vault_cert", connect)

    async def scenario() -> Any:
        first = await module.list_clusters(cert_manager=_CertManager(), fresh=False)
        assert first.late_nodes == [DEAD]
        silent.set()
        for _ in range(100):
            await asyncio.sleep(0.02)
            if len(cache.writes) > 1 and not swr._refreshing:
                break
        return await module.list_clusters(cert_manager=_CertManager(), fresh=False)

    second = asyncio.run(scenario())

    rows = {row.cluster_id: row for row in second.clusters}
    assert second.late_nodes == []
    assert rows[DEAD].status == ClusterStatus.OFFLINE
    assert dials == [DEAD]


def test_a_list_with_a_refused_row_is_never_cached(client, monkeypatch, cache) -> None:
    """A full pool refuses the row before anything is read, which says nothing about the cluster."""
    from app.routers import cluster_registration as module

    monkeypatch.setattr(module, "_CLUSTER_ROW_MAX_IN_FLIGHT", 0)

    rows = _rows(client)

    assert "did not finish in time" in rows[LIVE]["error_message"]
    assert cache.writes == []

    # The same read with every row answered is cached as before.
    monkeypatch.setattr(module, "_CLUSTER_ROW_MAX_IN_FLIGHT", 64)
    _rows(client)
    assert len(cache.writes) == 1


def test_a_finished_list_is_fresh_for_thirty_seconds(client, cache) -> None:
    """A cluster going down shows in the list within about 35 s.

    A recovery clears the cached list at once and a failure does not, so a cluster that stops
    answering reads online until the entry ages out; the fresh window bounds that delay.
    """
    from app.core.swr import SWR_MAX_STALE_SECONDS

    _rows(client)

    [(envelope, ttl)] = cache.writes
    assert envelope["s"] == 30
    assert ttl == 30 + SWR_MAX_STALE_SECONDS
