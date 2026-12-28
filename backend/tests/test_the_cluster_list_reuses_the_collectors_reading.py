"""A cluster list that expired takes the statuses the collector just read instead of reading again.

Reading every cluster's status takes as long as the slowest cluster, and the collector does it each
cycle for the dashboard. The reuse must never widen a scope, outlive a write, hide a failure or pass
an old reading off as a new one.
"""

import asyncio
import os
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app.core.cache import CacheManager  # noqa: E402
from app.models.schemas import NodeResources, NodeStatus  # noqa: E402
from app.routers import nodes  # noqa: E402
from app.services.lxd import health, status_share  # noqa: E402
from app.services.lxd.lxd_service import LXDService  # noqa: E402


def status(name, connected=True):
    return NodeStatus(
        name=name, endpoint=f"https://{name}:8443", connected=connected,
        resources=NodeResources.model_construct() if connected else None,
    )


@pytest.fixture
def cache():
    return CacheManager(redis_url=None)


@pytest.fixture(autouse=True)
def quiet_breaker(monkeypatch):
    monkeypatch.setattr(health, "is_tripped", lambda name: False)


def share(cache, *names, ago=0.0):
    status_share.publish(
        cache, [status(n) for n in names], started=time.time() - ago, before=status_share.generation(cache)
    )


def test_a_recent_reading_is_taken_for_the_named_clusters_only(cache):
    share(cache, "mine", "theirs", ago=20)
    taken, at = status_share.take(cache, ["mine", "new"])
    assert set(taken) == {"mine"}
    assert time.time() - at == pytest.approx(20, abs=2)


@pytest.mark.parametrize("change", [
    lambda c: c.invalidate_capacity_cache(),
    lambda c: c.invalidate_instance_cache(),
    lambda c: c.supersede_after_instance_change(),
    lambda c: c.supersede_after_recovery("mine"),
    lambda c: c.invalidate_cluster_reachability("mine"),
    lambda c: c.invalidate_after_access_change(),
])
def test_any_change_retires_the_share(cache, change):
    share(cache, "mine")
    change(cache)
    assert status_share.take(cache, ["mine"]) == ({}, None)


def test_a_change_during_the_sweep_is_not_shared(cache):
    before = status_share.generation(cache)
    cache.invalidate_capacity_cache()
    status_share.publish(cache, [status("mine")], started=time.time(), before=before)
    assert status_share.take(cache, ["mine"]) == ({}, None)


def test_an_old_reading_is_not_taken(cache):
    share(cache, "mine", ago=status_share.SHARED_STATUS_MAX_AGE_SECONDS + 1)
    assert status_share.take(cache, ["mine"]) == ({}, None)


def test_a_cluster_that_did_not_answer_or_failed_since_is_asked_again(cache, monkeypatch):
    status_share.publish(
        cache, [status("up"), status("down", connected=False), status("failed")],
        started=time.time(), before=status_share.generation(cache),
    )
    monkeypatch.setattr(health, "is_tripped", lambda name: name == "failed")
    assert set(status_share.take(cache, ["up", "down", "failed"])[0]) == {"up"}


class Service:
    check_nodes_status_async = LXDService.check_nodes_status_async

    def __init__(self, *names):
        self.names, self.asked = list(names), []

    def get_node_names(self):
        return self.names

    def _check_single_node_status(self, name, settings):
        self.asked.append(name)
        return status(name)


def read_list(monkeypatch, cache, service, *, fresh=False):
    monkeypatch.setattr(nodes, "get_cache_manager", lambda: cache)
    monkeypatch.setattr(nodes, "require_known_registry", lambda names: None)
    built = []

    async def serve(*, build, **_):
        built.append(await build())
        return SimpleNamespace(as_model=lambda model: built[0].value)

    async def attach(rows):
        return None

    monkeypatch.setattr(nodes.swr, "serve", serve)
    monkeypatch.setattr(nodes.hypervisor_releases, "attach", attach)
    response = asyncio.run(nodes.get_nodes_status(lxd_service=service, fresh=fresh, _rbac=None))
    return response, built[0]


def test_the_list_asks_only_the_clusters_nobody_read_and_keeps_the_order(monkeypatch, cache):
    share(cache, "a", "c", "outside", ago=40)
    service = Service("a", "b", "c")
    response, built = read_list(monkeypatch, cache, service)
    assert service.asked == ["b"]
    assert [n.name for n in response.nodes] == ["a", "b", "c"]
    assert time.time() - response.collected_at.timestamp() == pytest.approx(40, abs=2)
    assert built.fresh_for == pytest.approx(140, abs=2), "an older reading expires that much sooner"


def test_refresh_reads_every_cluster(monkeypatch, cache):
    share(cache, "a", "b")
    service = Service("a", "b")
    _, built = read_list(monkeypatch, cache, service, fresh=True)
    assert sorted(service.asked) == ["a", "b"]
    assert built.fresh_for == 180


def test_a_sweep_nobody_answered_retires_the_reading_before_it(cache):
    share(cache, "a", ago=30)
    status_share.publish(
        cache, [status("a", connected=False)], started=time.time(), before=status_share.generation(cache)
    )
    assert status_share.take(cache, ["a"]) == ({}, None)


def test_a_failure_after_the_reading_outlasts_the_breakers_trip(cache, monkeypatch):
    share(cache, "a", "b", ago=80)
    failed = {"a": time.time() - 65, "b": time.time() - 85}
    monkeypatch.setattr(health, "failure_times", lambda: failed)
    assert set(status_share.take(cache, ["a", "b"])[0]) == {"b"}


@pytest.mark.parametrize("write", [
    lambda c: c.invalidate_capacity_cache(), lambda c: c.supersede_capacity(),
])
def test_a_write_removes_the_reading_even_if_its_token_is_lost(cache, write):
    share(cache, "a")
    write(cache)
    for key in list(cache.memory_cache.cache):
        if "resource_list_generation" in key or "superseded" in key:
            cache.memory_cache.delete(key)
    assert status_share.take(cache, ["a"]) == ({}, None)
