"""Networks, profiles and ACLs answer at the per-cluster wall and name the cluster still reading.

An ACL list is cached, so every ACL write clears it, whatever way the write ends.
"""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from app.core import org_scope, swr
from app.core.cache import CacheManager
from app.core.blocking import BlockingTimeout
from app.routers import network_acls, networks, profiles
from app.services.lxd import fanout
from app.services.lxd.fanout import NodeRead

LISTS = [
    (networks, "_fetch_networks_for_node", networks.list_networks, "networks"),
    (profiles, "_fetch_profiles_for_node", profiles.list_profiles, "profiles"),
    (network_acls, "_fetch_acls_for_node", network_acls.list_network_acls, "acls"),
]


@pytest.fixture
def cache(monkeypatch):
    manager = CacheManager(redis_url=None)
    for module in (networks, profiles, network_acls):
        monkeypatch.setattr(module, "get_cache_manager", lambda: manager)
    org_scope.set_allowed_clusters(None)
    fanout._late.clear()
    yield manager
    fanout._late.clear()


def _service(*nodes):
    return SimpleNamespace(
        connection_manager=SimpleNamespace(get_node_names=lambda: list(nodes), has_attempted=lambda _n: True),
        get_node_names=lambda: list(nodes),
    )


@pytest.mark.parametrize("module,reader,handler,rows", LISTS, ids=["networks", "profiles", "acls"])
async def test_the_answer_does_not_wait_past_the_wall(monkeypatch, cache, module, reader, handler, rows):
    release = threading.Event()

    def read(_svc, node, _project=None):
        if node == "slow":
            release.wait(10)
        return NodeRead()

    monkeypatch.setattr(module, reader, read)
    monkeypatch.setattr(fanout, "CLUSTER_WALL_SECONDS", 0.05)
    try:
        body = await handler(host=None, project=None, lxd_service=_service("quick", "slow"), fresh=False)
    finally:
        release.set()
        # The late read finishes inside this test's loop, as it does in a running worker.
        for entry in list(fanout._late.values()):
            if entry.pending is not None:
                await asyncio.wait_for(asyncio.wait([entry.pending]), 5)
        await asyncio.gather(*swr._refreshing.values(), return_exceptions=True)
    assert body.late_nodes == ["slow"] and body.unreachable_nodes == []
    assert body.collected_at is not None and getattr(body, rows) == []


@pytest.mark.parametrize("module,reader,handler,rows", LISTS, ids=["networks", "profiles", "acls"])
async def test_a_second_visit_reads_no_cluster(monkeypatch, cache, module, reader, handler, rows):
    calls = []
    monkeypatch.setattr(module, reader, lambda _svc, node, _project=None: calls.append(node) or NodeRead())
    for _ in range(2):
        await handler(host=None, project=None, lxd_service=_service("a"), fresh=False)
    assert calls == ["a"]
    await handler(host=None, project=None, lxd_service=_service("a"), fresh=True)
    assert calls == ["a", "a"]


@pytest.mark.parametrize("ending", [None, RuntimeError("refused"), BlockingTimeout("acl", 1.0), asyncio.CancelledError()])
async def test_an_acl_write_clears_the_list_however_it_ends(monkeypatch, cache, ending):
    cache.set(swr.NAMESPACE, "network_acls:list:e1:x", {"old": True})

    async def write(*_a, **_k):
        if ending is not None:
            raise ending

    monkeypatch.setattr(network_acls, "_run_acl_write", write)
    try:
        await network_acls._run_acl_change(lambda: None, host="a", label="t")
    except BaseException as exc:  # noqa: BLE001 - the ending under test
        assert exc is ending
    assert cache.get(swr.NAMESPACE, "network_acls:list:e1:x") is None
