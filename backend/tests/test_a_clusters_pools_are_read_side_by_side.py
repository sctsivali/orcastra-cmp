"""Pool usage is read side by side: one large pool takes seconds, and the page waited for the sum."""

import os
import threading
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app.routers import regions, storage_pools  # noqa: E402
from app.services.lxd import pool_resource_failures  # noqa: E402

NAMES = ("hdd", "nvme", "broken")


@pytest.fixture
def together(monkeypatch):
    """A pool read that finishes only once every pool of the cluster is being read."""
    barrier = threading.Barrier(len(NAMES), timeout=5)

    def read(cluster, name, get):
        barrier.wait()
        if name == "broken":
            raise RuntimeError("dataset is missing")
        return SimpleNamespace(json=lambda: {"metadata": {"space": {"total": 100, "used": 40}}})

    monkeypatch.setattr(pool_resource_failures, "read", read)


def _pools():
    return [
        SimpleNamespace(name=n, driver="zfs", used_by=[], resources=SimpleNamespace(get=None)) for n in NAMES
    ]


def test_the_usage_read_keeps_every_answer_and_drops_only_the_broken_pool(monkeypatch, together):
    monkeypatch.setattr(storage_pools, "tenant_acl_can_view_lxd_used_by", lambda *a: True)
    monkeypatch.setattr(storage_pools, "_serialize_pool_resources", lambda response: response.json()["metadata"])
    client = SimpleNamespace(storage_pools=SimpleNamespace(all=_pools))
    service = SimpleNamespace(get_client_with_reconnect=lambda name: client)
    result = storage_pools._fetch_node_pool_resources(service, None, "nuc1")
    assert list(result) == ["nuc1-hdd", "nuc1-nvme"]


def test_a_pool_the_tenant_cannot_see_is_never_read(monkeypatch):
    read = []
    monkeypatch.setattr(pool_resource_failures, "read", lambda c, name, get: read.append(name))
    monkeypatch.setattr(storage_pools, "tenant_acl_can_view_lxd_used_by", lambda *a: False)
    client = SimpleNamespace(storage_pools=SimpleNamespace(all=_pools))
    service = SimpleNamespace(get_client_with_reconnect=lambda name: client)
    assert storage_pools._fetch_node_pool_resources(service, {}, "nuc1") == {}
    assert read == []


def test_a_region_reads_its_pools_side_by_side(together):
    import inspect

    client = SimpleNamespace(api=SimpleNamespace(
        storage_pools={n: SimpleNamespace(resources=SimpleNamespace(get=None)) for n in NAMES}
    ))
    readings = regions._pool_readings(client, "nuc1", _pools())
    assert [r.name for r in readings] == ["hdd", "nvme"]
    assert "_pool_readings(client, cluster_id, pools)" in inspect.getsource(regions.build_regions_overview)
