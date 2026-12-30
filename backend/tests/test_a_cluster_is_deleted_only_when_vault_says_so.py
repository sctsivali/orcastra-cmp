"""A deletion is a success only once the cluster's record and certificate are gone from Vault.

Each Vault delete was best effort and its failure only logged, so "deleted successfully" could leave
the cluster's private key behind and the cluster still listed, with its organization's binding gone
and nobody able to finish. A delete Vault did not confirm is tried again, then checked against the
registry itself; what is still there is a 503 that leaves the binding, so the same person can repeat
it. Every outcome is in the activity log.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.core.vault_client import VaultClientError
from app.routers import cluster_registration as routes
from app.services import cluster_vault_erase
from app.services.lxd_certs.storage import RegistryRead

CLUSTER = "qa-c1"
PARTS = {"metadata", "secrets", "certs", "pending_certs"}


class _Vault:
    """KV v2: a folder is listed while any document under it still has metadata."""

    def __init__(self):
        self.documents = set(PARTS)
        self.refuse = {}
        self.reachable = True
        self.deletes = []

    def _part(self, path):
        return path.split(f"/{CLUSTER}")[1].strip("/")

    def vault_delete(self, path):
        if not self.reachable:
            raise VaultClientError("Vault delete failed", status_code=503)

    def vault_delete_metadata(self, path):
        part = self._part(path)
        self.deletes.append(part)
        if not self.reachable or self.refuse.get(part, 0) > 0:
            self.refuse[part] = self.refuse.get(part, 0) - 1
            raise VaultClientError("Vault delete failed", status_code=503)
        self.documents.discard(part)


class _Db:
    def __init__(self):
        self.statements = []

    async def execute(self, statement):
        self.statements.append(str(statement))
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    rollback = commit

    @property
    def unbound(self):
        return any("DELETE FROM organization_clusters" in s for s in self.statements)


@pytest.fixture
def world(monkeypatch):
    vault, db, rows = _Vault(), _Db(), []

    async def nothing(*_a, **_k):
        return None

    async def forgotten(*_a, **_k):
        return {}

    @asynccontextmanager
    async def lock(*_a, **_k):
        yield

    async def trust(*_a, **_k):
        return SimpleNamespace(commands=[], complete=True)

    def read_registry(use_cache=True, **_k):
        assert use_cache is False, "a cached list cannot say the cluster is gone"
        if not vault.reachable:
            return RegistryRead(cluster_ids=[], source="last_known", readable=False)
        return RegistryRead(cluster_ids=[CLUSTER] if vault.documents else [], source="vault", readable=True)

    manager = SimpleNamespace(vault=vault, clusters_path="secret/data/clusters", read_registry=read_registry)
    for name in ("verify_whole_cluster_access", "assert_cluster_not_migration_fenced"):
        monkeypatch.setattr(routes, name, nothing)
    monkeypatch.setattr(routes, "verify_cluster_access", lambda *_a: None)
    monkeypatch.setattr(routes, "serialize_cluster_share", lock)
    monkeypatch.setattr(routes, "forget_cluster_records", forgotten)
    monkeypatch.setattr(routes.cluster_generations, "end_registration", nothing)
    monkeypatch.setattr(routes.cluster_generations, "active_registration", nothing)
    monkeypatch.setattr(routes.cluster_generations, "changed", lambda: None)
    monkeypatch.setattr(routes.trust_store, "cluster_cert_lock", lock)
    monkeypatch.setattr(routes.trust_store, "delete_for_cluster", nothing)
    monkeypatch.setattr(routes.trust_cleanup, "remove_trust_for_deregistration", trust)
    monkeypatch.setattr(routes.activity_logger, "log_activity", lambda **k: rows.append(k))
    monkeypatch.setattr("app.services.key_grant_hygiene.strip_cluster_from_key_grants", nothing)
    monkeypatch.setattr("app.services.lxd_service.get_lxd_service", lambda: SimpleNamespace(
        connection_manager=SimpleNamespace(remove_connection=lambda _c: None), cert_manager=manager))
    monkeypatch.setattr(cluster_vault_erase, "RETRY_PAUSE_SECONDS", 0)

    async def delete():
        return await routes.delete_cluster(CLUSTER, manager, db, None, object())

    return SimpleNamespace(vault=vault, db=db, rows=rows, delete=delete)


def _outcome(world):
    return [r for r in world.rows if r["action"] == "cluster.delete"]


async def test_a_clean_deletion_succeeds(world):
    answer = await world.delete()

    assert answer.success and world.vault.documents == set()
    assert world.db.unbound
    assert [r["result"] for r in _outcome(world)] == ["success"]


async def test_one_refused_delete_is_tried_again(world):
    world.vault.refuse = {"certs": 1}
    answer = await world.delete()

    assert answer.success and world.vault.documents == set()
    assert world.vault.deletes.count("certs") == 2 and world.vault.deletes.count("secrets") == 1


async def test_a_private_key_left_in_vault_is_not_a_success(world):
    world.vault.refuse = {"certs": 9}
    with pytest.raises(HTTPException) as caught:
        await world.delete()

    assert caught.value.status_code == 503
    assert "Delete it again" in caught.value.detail
    assert not world.db.unbound, "without the binding the organization could not finish the deletion"
    [row] = _outcome(world)
    assert row["result"] == "failure" and row["error_code"] == "DELETE_INCOMPLETE"
    assert row["details"]["left_in_vault"] == ["certs"]


async def test_the_same_person_finishes_it_later(world):
    world.vault.refuse = {"certs": 2}
    with pytest.raises(HTTPException):
        await world.delete()
    answer = await world.delete()

    assert answer.success and world.db.unbound and world.vault.documents == set()


async def test_an_unreachable_vault_is_not_taken_for_an_empty_one(world):
    world.vault.reachable = False
    with pytest.raises(HTTPException) as caught:
        await world.delete()

    assert caught.value.status_code == 503
    assert not world.db.unbound


async def test_a_delete_that_landed_although_its_answer_was_lost_is_a_success(world):
    lost = world.vault.vault_delete_metadata

    def answer_lost(path):
        lost(path)
        if path.endswith("/certs"):
            raise VaultClientError("Vault delete failed", status_code=None)

    world.vault.vault_delete_metadata = answer_lost
    answer = await world.delete()

    assert answer.success and world.db.unbound


async def test_a_binding_that_could_not_be_removed_is_not_a_success(world):
    execute = world.db.execute

    async def broken(statement):
        if "organization_clusters" in str(statement):
            raise RuntimeError("deadlock detected")
        return await execute(statement)

    world.db.execute = broken
    with pytest.raises(HTTPException) as caught:
        await world.delete()

    assert caught.value.status_code == 503
    assert _outcome(world)[0]["error_code"] == "DELETE_INCOMPLETE"
    assert _outcome(world)[0]["details"]["organization_binding_left"] is True
