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
from sqlalchemy.exc import DBAPIError

from app.core.error_sanitizer import public_server_detail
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

    left_on_the_cluster, kept = [], {"rows": True}

    async def trust(*_a, **_k):
        return SimpleNamespace(commands=list(left_on_the_cluster), complete=not left_on_the_cluster)

    async def forget_trust(*_a, **_k):
        kept["rows"] = False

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
    again = {"registered": None}

    async def active(*_a, **_k):
        return again["registered"]

    monkeypatch.setattr(routes.cluster_generations, "active_registration", active)
    monkeypatch.setattr(routes.cluster_generations, "changed", lambda: None)
    monkeypatch.setattr(routes.trust_store, "cluster_cert_lock", lock)
    monkeypatch.setattr(routes.trust_store, "delete_for_cluster", forget_trust)
    monkeypatch.setattr(routes.trust_cleanup, "remove_trust_for_deregistration", trust)
    monkeypatch.setattr(routes.activity_logger, "log_activity", lambda **k: rows.append(k))
    monkeypatch.setattr("app.services.key_grant_hygiene.strip_cluster_from_key_grants", nothing)
    monkeypatch.setattr("app.services.lxd_service.get_lxd_service", lambda: SimpleNamespace(
        connection_manager=SimpleNamespace(remove_connection=lambda _c: None), cert_manager=manager))
    monkeypatch.setattr(cluster_vault_erase, "RETRY_PAUSE_SECONDS", 0)

    async def delete():
        return await routes.delete_cluster(CLUSTER, manager, db, None, object())

    return SimpleNamespace(
        vault=vault, db=db, rows=rows, delete=delete, commands=left_on_the_cluster, trust=kept, again=again)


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
    assert "Delete it again" in caught.value.detail["message"]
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


async def test_a_deadlock_on_the_binding_is_tried_again(world):
    """Out of Vault the cluster is off the list, so nobody could repeat the deletion from there."""
    execute, failures = world.db.execute, [DBAPIError("DELETE", {}, Exception("deadlock detected"))]

    async def deadlocked(statement):
        if "organization_clusters" in str(statement) and failures:
            raise failures.pop()
        return await execute(statement)

    world.db.execute = deadlocked
    answer = await world.delete()

    assert answer.success and world.db.unbound


async def test_the_commands_for_the_cluster_itself_survive_an_unfinished_deletion(world):
    """The certificates still trusted there are named now, and again when the deletion is repeated.

    Whole: the answer passes the filter every 5xx passes, which cuts a long text."""
    commands = [f"lxc config trust remove {digit * 64}" for digit in "abc"]
    world.commands.extend(commands)
    world.vault.refuse = {"certs": 9}
    with pytest.raises(HTTPException) as caught:
        await world.delete()

    shown = public_server_detail(caught.value.status_code, caught.value.detail, "ref")
    assert shown["commands"] == commands and "Delete it again" in shown["message"]
    assert _outcome(world)[-1]["details"]["manual_trust_commands"] == world.commands
    assert _outcome(world)[-1]["details"]["trust_cleanup_complete"] is False
    assert world.trust["rows"], "the superseded certificates are still tracked for the next try"

    world.vault.refuse = {}
    answer = await world.delete()
    assert answer.success and answer.manual_trust_commands == world.commands and not answer.trust_cleanup_complete
    assert not world.trust["rows"]


async def test_documents_of_a_registration_made_meanwhile_are_not_erased_again(world):
    world.vault.refuse = {"certs": 1}
    world.again["registered"] = object()
    await world.delete()

    assert world.vault.deletes.count("certs") == 1 and "certs" in world.vault.documents
    assert not world.db.unbound
