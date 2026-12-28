"""A person who is removed also loses the API keys and cluster certificates they made there.

Both kept working after the removal: the key acts for its maker, and the certificate opens the cluster
without the dashboard. Whatever other people and other clusters depend on has to survive it.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update

from app.core.rbac import ROLE_HIERARCHY, Role
from app.core.vault_client import VaultClientError
from app.editions import Edition, use_edition
from app.models.access_ending_models import DONE, EVERYTHING, KEPT, WAITING, AccessEnding
from app.models.db_models import (
    Organization, OrganizationCluster, OrganizationMember, TenantAccessPolicy, TenantPolicyRule,
)
from app.routers import integrations, my_keys, user_groups
from app.services import authentik_sync, ended_access, key_grant_hygiene, maker_rights
from app.services.authentik_role_reading import RoleReading
from app.services.organization_service import OrganizationService
from tests._cluster_access_world import (
    ASKER, LOCAL, OTHER_RUNNER, RUNNER, SECOND, SYNCED, SYNCED_RUNNER, admin, maker, user, world,
)
from tests.test_a_member_push_names_its_organization import hub  # noqa: F401
from tests.test_a_removal_is_kept_until_orcahub_takes_it import authentik  # noqa: F401

KEYS = f"secret/data/{integrations.VAULT_INTEGRATIONS_PATH}/api_keys"
CERTIFICATES = f"secret/data/{my_keys.VAULT_KEYS_PATH}"
LAST_LOOK = ended_access.LOOK_AGAIN_AFTER[-1]


class Store:
    """Vault as the two key pages use it, and the clusters the certificates are on."""

    vault_addr, headers = "https://vault.example.test", {}

    def __init__(self) -> None:
        self.records: Dict[str, Dict[str, Any]] = {}
        self.down = False
        self.unreadable: Optional[str] = None
        self.away: set = set()
        self.registered = ["lab", "shared", "synced", "sold"]
        self.on_the_cluster: List[str] = []
        self.session = SimpleNamespace(request=self._list, get=self._list)

    def _list(self, *args: Any, **_options: Any) -> Any:
        if self.down:
            raise ConnectionError("no answer")
        root = args[-1].split("/v1/")[1].replace("/metadata/", "/data/", 1)
        names = sorted({path[len(root) + 1:].split("/")[0] for path in self.records if path.startswith(root + "/")})
        return SimpleNamespace(
            status_code=200 if names else 404, raise_for_status=lambda: None, json=lambda: {"data": {"keys": names}}
        )

    def vault_read(self, path: str, use_cache: bool = True) -> Dict[str, Any]:
        if self.down or (self.unreadable and self.unreadable in path):
            raise VaultClientError("Vault read failed: 503", status_code=503)
        if path not in self.records:
            raise VaultClientError("Vault read failed: 404", status_code=404)
        return dict(self.records[path])

    def vault_kv_put(self, path: str, data: Dict[str, Any]) -> None:
        self.records[path] = dict(data)

    def key(self, key_id: str, *clusters: str, by: str = ASKER, **fields: Any) -> None:
        self.records[f"{KEYS}/{key_id}/secret"] = {"hash": "h", "shown_to": fields.pop("shown_to", None)}
        self.records[f"{KEYS}/{key_id}/metadata"] = {
            "id": key_id, "name": f"{key_id} name", "created_by": by, "is_active": True, "is_revoked": False,
            "cluster_permissions": [{"cluster_id": cluster, "projects": ["*"]} for cluster in clusters], **fields,
        }

    def certificate(
        self, key_id: str, cluster: str, by: str = ASKER, level: str = "admin", project: str = "default", **fields: Any
    ) -> None:
        self.on_the_cluster.append(key_id)
        self.records[f"{CERTIFICATES}/{key_id}/metadata"] = {
            "id": key_id, "node": cluster, "owner_email": by, "name": key_id, "auth_level": level, "project": project, **fields,
        }

    def rotated(self, key_id: str, by: str, at: Optional[str] = None) -> None:
        self.records[f"{KEYS}/{key_id}/secret"].update(shown_to=by, shown_at=at)

    def opens(self, key_id: str) -> List[str]:
        metadata = self.records[f"{KEYS}/{key_id}/metadata"]
        if metadata["is_revoked"] or not metadata["is_active"]:
            return []
        return [grant["cluster_id"] for grant in metadata["cluster_permissions"]]

    def revoked(self, key_id: str) -> bool:
        return self.records[f"{KEYS}/{key_id}/metadata"]["is_revoked"]


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Store:
    store = Store()
    monkeypatch.setattr(integrations, "get_vault_integrations_client", lambda: store)
    monkeypatch.setattr(my_keys, "get_vault_keys_client", lambda: store)

    async def client_for(_service: Any, node: str, **_label: Any) -> Any:
        return None if node in store.away else node

    def revoke(_client: Any, metadata: Dict[str, Any]) -> List[str]:
        store.on_the_cluster.remove(metadata["id"])
        return []

    async def recorded(*_args: Any) -> None:
        return None

    async def none_installed(*_args: Any) -> Any:
        return ended_access._Outcome(DONE)

    # Their tables have columns SQLite cannot create; see test_ending_keys_settles_once_on_postgres.py.
    monkeypatch.setattr(ended_access, "_suspend_own_add_ons", none_installed)

    from app.services import lxd_service

    monkeypatch.setattr(my_keys, "client_for", client_for)
    monkeypatch.setattr(my_keys.client_identities, "revoke", revoke)
    monkeypatch.setattr(my_keys, "delete_key_from_vault", lambda _v, key_id: store.records.pop(f"{CERTIFICATES}/{key_id}/metadata"))
    monkeypatch.setattr(my_keys.my_keys_registry, "record_deleted", recorded)
    monkeypatch.setattr(
        lxd_service, "get_lxd_service", lambda: SimpleNamespace(get_node_names=lambda: store.registered)
    )
    return store


@pytest.fixture
def role(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """What the identity provider says about the removed person. None is no answer."""
    state: Dict[str, Any] = {"now": Role.PARTNER}

    async def role_now(_email: str) -> Optional[Role]:
        return state["now"]

    monkeypatch.setattr(maker_rights, "role_now", role_now)
    return state


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    from app.services import activity_logger

    rows: List[Dict[str, Any]] = []
    monkeypatch.setattr(activity_logger.get_activity_logger(), "log_activity", lambda **row: rows.append(row))
    return rows


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Any:
    clock = SimpleNamespace(ahead=timedelta())
    real = ended_access.now
    monkeypatch.setattr(ended_access, "now", lambda: real() + clock.ahead)
    return clock


async def _joined(
    db: Any, organization: int = LOCAL, role: str = "partner", who: str = ASKER, at: Optional[datetime] = None
) -> None:
    db.add(OrganizationMember(
        organization_id=organization, user_email=who, role=role, invited_by=RUNNER, **({"joined_at": at} if at else {}),
    ))
    await db.commit()


async def _removed(db: Any, organization: int = LOCAL, who: str = ASKER) -> None:
    assert await OrganizationService(db).remove_member(organization, who, RUNNER)


async def _sells(db: Any) -> None:
    """SYNCED sells its cluster to a buyer, which proves that it is the home of its key."""
    db.add(Organization(
        id=9, name="Buyer", slug="buyer", source="orcahub", external_id="ext-9", api_key_id="oak_one", created_by="system",
    ))
    await db.commit()
    db.add(OrganizationCluster(organization_id=9, cluster_id="synced", registered_by=None))
    await db.commit()


async def _row(db: Any, cluster: str = "lab") -> AccessEnding:
    return (await db.execute(
        select(AccessEnding).where(AccessEnding.cluster_id == cluster, AccessEnding.user_email == ASKER.lower())
        .execution_options(populate_existing=True)
    )).scalar_one()


async def _swept(db: Any) -> None:
    while await ended_access.sweep(maker(db)):
        pass


# ── what ends ─────────────────────────────────────────────────────────────────────────────────

async def test_their_key_and_certificate_end_and_nobody_elses(store, role, audits) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_theirs", "lab")
    store.key("oak_in_capitals", "lab", by=ASKER.upper())
    store.key("oak_colleague", "lab", by=RUNNER)
    store.certificate("cert_theirs", "lab")
    store.certificate("cert_colleague", "lab", by=RUNNER)
    await _removed(db)
    await _swept(db)
    assert store.revoked("oak_theirs") and store.revoked("oak_in_capitals")
    assert store.opens("oak_colleague") == ["lab"]
    assert store.on_the_cluster == ["cert_colleague"]
    ended = [row for row in audits if row["action"] in ("integration.api_key.revoke", "user.ssh_key.delete")]
    assert sorted(row["target_id"] for row in ended) == ["cert_theirs", "oak_in_capitals", "oak_theirs"]
    for row in ended:
        assert row["system"] and row["target_organization_id"] == LOCAL
        assert (row["details"]["member"], row["details"]["removed_by"]) == (ASKER.lower(), RUNNER)


async def test_a_key_keeps_the_clusters_they_still_have(store, role, audits) -> None:
    db = await world()
    await _joined(db)
    await _joined(db, SECOND)
    store.key("oak_two_teams", "lab", "shared")
    await _removed(db)
    await _swept(db)
    assert store.opens("oak_two_teams") == ["shared"], "SECOND still gives them this one"


async def test_one_key_for_two_lost_clusters_is_revoked_not_left_empty(store, role, audits) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_both", "lab", "shared")
    await _removed(db)
    await _swept(db)
    assert store.revoked("oak_both")


@pytest.mark.parametrize("how", ["created-the-organization", "administrator"])
async def test_whoever_still_runs_the_cluster_keeps_everything(store, role, audits, how) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_theirs", "lab")
    store.certificate("cert_theirs", "lab")
    if how == "created-the-organization":
        (await db.get(Organization, LOCAL)).created_by = ASKER
    else:
        role["now"] = Role.ADMIN
    await db.commit()
    await _removed(db)
    await _swept(db)
    assert store.opens("oak_theirs") == ["lab"] and store.on_the_cluster == ["cert_theirs"]


async def test_whoever_registered_the_cluster_keeps_the_key_and_not_the_whole_cluster(store, role, audits) -> None:
    db = await world()
    await _joined(db)
    db.add(OrganizationCluster(organization_id=None, cluster_id="lab", registered_by=ASKER.upper()))
    await db.commit()
    store.key("oak_theirs", "lab")
    store.certificate("cert_theirs", "lab")
    await _removed(db)
    await _swept(db)
    assert store.opens("oak_theirs") == ["lab"]
    assert store.on_the_cluster == [], "the organization that removed them holds the cluster too"


@pytest.mark.parametrize("row", ["member", "tenant"])
async def test_a_lesser_row_in_another_organization_keeps_the_key_and_not_the_certificate(store, role, audits, clock, row) -> None:
    db = await world()
    await _joined(db)
    await _joined(db, SECOND, role=row)
    db.add(TenantAccessPolicy(id=70, organization_id=LOCAL, name="another team's", created_by=RUNNER))
    await db.commit()
    db.add(TenantPolicyRule(policy_id=70, cluster_id="shared", project_name="theirs"))
    await db.commit()
    store.key("oak_theirs", "shared")
    store.certificate("cert_whole", "shared")
    store.certificate("cert_default", "shared", level="standard")
    store.certificate("cert_project", "shared", level="standard", project="theirs")
    await _removed(db)
    await _swept(db)
    assert store.opens("oak_theirs") == ["shared"], "the dashboard narrows it when it is used"
    assert store.on_the_cluster == [], "LXD narrows nothing, and SECOND names no project for them"


async def test_a_certificate_for_a_project_of_the_organization_they_still_run_stays(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    await _joined(db, SECOND)
    db.add(TenantAccessPolicy(id=71, organization_id=SECOND, name="ours", created_by=OTHER_RUNNER))
    await db.commit()
    db.add_all([
        TenantPolicyRule(policy_id=71, cluster_id="shared", project_name="ours"),
        TenantPolicyRule(policy_id=71, cluster_id="shared", project_name="default"),
    ])
    await db.commit()
    store.certificate("cert_ours", "shared", level="standard", project="ours")
    store.certificate("cert_default", "shared", level="standard")
    store.certificate("cert_another", "shared", level="standard", project="another")
    store.certificate("cert_whole", "shared", level="admin", project="ours")
    await _removed(db)
    await _swept(db)
    assert store.on_the_cluster == ["cert_ours"]


@pytest.mark.parametrize("why", ["the-buyers-partner", "recorded-as-its-creator"])
async def test_what_was_only_sold_keeps_neither(store, role, audits, clock, why) -> None:
    db = await world()
    await _joined(db)
    if why == "the-buyers-partner":
        await _joined(db, SYNCED)
    else:
        (await db.get(Organization, SYNCED)).created_by = ASKER.lower()
    db.add(OrganizationCluster(organization_id=SYNCED, cluster_id="lab", registered_by=None))
    await db.commit()
    store.key("oak_theirs", "lab")
    store.certificate("cert_theirs", "lab")
    await _removed(db)
    await _swept(db)
    assert store.revoked("oak_theirs") and store.on_the_cluster == []


async def test_a_buyers_own_server_is_not_a_reason_for_the_seller_to_keep_a_key(store, role, audits) -> None:
    db = await world()
    (await db.get(Organization, SYNCED)).created_by = ASKER.lower()
    await db.commit()
    assert not await maker_rights.reaches_as_a_partner(db, ASKER.lower(), "synced")
    await _joined(db, SYNCED, role="member")
    assert await maker_rights.reaches_as_a_partner(db, ASKER.lower(), "synced")
    (await db.get(Organization, SYNCED)).is_active = False
    await db.commit()
    assert not await maker_rights.reaches_as_a_partner(db, ASKER.lower(), "synced")


@pytest.mark.parametrize("organization,registered_by,granted_by,counts", [
    (SYNCED, None, None, False), (SYNCED, None, "ops@example.test", True), (SYNCED, "buyer@example.test", None, True),
    (LOCAL, None, None, True),
])
async def test_only_a_sale_is_no_reason_to_keep_a_key(organization, registered_by, granted_by, counts) -> None:
    db = await world()
    db.add(OrganizationCluster(
        organization_id=organization, cluster_id="edge", registered_by=registered_by, granted_by=granted_by,
    ))
    await _joined(db, organization, role="member")
    assert await maker_rights.reaches_as_a_partner(db, ASKER.lower(), "edge") == counts
    assert not await maker_rights.reaches_as_a_partner(db, "stranger@example.test", "edge")


async def test_another_organization_cannot_end_a_teammates_keys_by_adding_and_removing_them(
    store, role, audits, hub, authentik, clock,  # noqa: F811
) -> None:
    db = await world()
    await OrganizationService(db).add_member(LOCAL, ASKER, "member", RUNNER)
    store.key("oak_teammate", "shared")
    await OrganizationService(db).add_member(SECOND, ASKER, "member", OTHER_RUNNER)
    await user_groups.remove_user_from_all(ASKER, user(OTHER_RUNNER), db)
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert store.opens("oak_teammate") == ["shared"]


LONG_AGO, JOINED, SINCE = "2026-01-01T00:00:00+00:00", datetime(2026, 2, 1), "2026-03-01T00:00:00Z"


@pytest.mark.parametrize("now_is", [Role.PARTNER, Role.TENANT])
async def test_a_buyer_cannot_end_what_the_seller_gave(store, role, audits, clock, now_is) -> None:
    """A buyer adds somebody who used to work for the seller, and removes them again."""
    db = await world()
    db.add(OrganizationCluster(organization_id=SYNCED, cluster_id="lab", registered_by=None))
    await _joined(db, SYNCED, at=JOINED)
    role["now"] = now_is
    store.key("oak_before", "lab", created_at=LONG_AGO)
    store.key("oak_since", "lab", created_at=SINCE)
    store.key("oak_taken_over", "lab", by=RUNNER, created_at=LONG_AGO)
    store.rotated("oak_taken_over", by=ASKER, at=SINCE)
    store.key("oak_of_no_known_age", "lab", created_at="yesterday")
    store.certificate("cert_before", "lab", created_at="2026-01-01T00:00:00")
    store.certificate("cert_since", "lab", created_at=SINCE)
    await _removed(db, SYNCED)
    await _swept(db)
    assert store.opens("oak_before") == ["lab"] and store.on_the_cluster == ["cert_before"]
    assert all(store.revoked(key) for key in ("oak_since", "oak_taken_over", "oak_of_no_known_age"))


@pytest.mark.parametrize("organization,registered_by,granted_by", [
    (SYNCED, "x@example.test", None), (SYNCED, None, "ops@example.test"), (SECOND, None, None),
])
async def test_where_the_organization_holds_the_cluster_age_does_not_matter(
    store, role, audits, organization, registered_by, granted_by,
) -> None:
    """They may have made it in the organization they left before this one."""
    db = await world()
    db.add(OrganizationCluster(organization_id=organization, cluster_id="lab", registered_by=registered_by, granted_by=granted_by))
    await _joined(db, organization, at=JOINED)
    store.key("oak_before", "lab", created_at=LONG_AGO)
    store.certificate("cert_before", "lab", created_at=LONG_AGO)
    await _removed(db, organization)
    await _swept(db)
    assert store.revoked("oak_before") and store.on_the_cluster == []


async def test_a_co_holder_cannot_end_a_partners_certificate_by_adding_and_removing_them(store, role, audits) -> None:
    db = await world()
    await _joined(db, at=datetime(2025, 1, 1))
    await _joined(db, SECOND, role="member", at=JOINED)
    store.certificate("cert_before", "shared", created_at=LONG_AGO)
    store.certificate("cert_since", "shared", created_at=SINCE)
    await _removed(db, SECOND)
    await _swept(db)
    assert store.on_the_cluster == ["cert_before"]
    await _removed(db)
    await _swept(db)
    assert store.on_the_cluster == [], "the organization that gave it ends it"


async def test_a_taken_role_ends_what_a_buyer_could_not(store, role, audits, hub, authentik, clock) -> None:  # noqa: F811
    db = await world()
    db.add(OrganizationCluster(organization_id=SYNCED, cluster_id="lab", registered_by=None))
    await _joined(db, SYNCED, at=JOINED)
    store.key("oak_before", "lab", created_at=LONG_AGO)
    await _removed(db, SYNCED)
    await user_groups.remove_user_from_all(ASKER, admin(), db)
    role["now"], clock.ahead = Role.TENANT, LAST_LOOK * 2
    await _swept(db)
    assert store.revoked("oak_before")


async def test_a_row_that_spares_older_keys_does_not_stand_in_for_a_taken_role(store, role, audits, clock) -> None:
    db = await world()
    db.add(OrganizationCluster(organization_id=SYNCED, cluster_id="lab", registered_by=None))
    store.key("oak_before", "lab", created_at=LONG_AGO)
    await ended_access.record_everything(db, ASKER, by="ops@example.test")
    await ended_access.record(db, [(SYNCED, ASKER, JOINED)], by=RUNNER)
    await db.commit()
    role["now"], clock.ahead = Role.TENANT, LAST_LOOK * 2
    await _swept(db)
    assert store.revoked("oak_before")


@pytest.mark.parametrize("first_is_finished", [False, True])
async def test_an_unfinished_removal_keeps_its_own_reach(store, role, audits, first_is_finished) -> None:
    db = await world()
    await ended_access.record(db, [(LOCAL, ASKER, datetime(2025, 1, 1)), (LOCAL, ASKER.lower(), JOINED)], by=RUNNER)
    if first_is_finished:
        (await _row(db)).state = DONE
    await db.commit()
    await ended_access.record(db, [(LOCAL, ASKER, JOINED)], by=RUNNER)
    await db.commit()
    assert (await _row(db)).member_since == (JOINED if first_is_finished else datetime(2025, 1, 1))


async def test_a_taken_role_is_not_undone_by_a_removal_that_follows(store, role, audits) -> None:
    """The open row already ends everything there, so when they joined does not matter again."""
    db = await world()
    await ended_access.record(db, [(LOCAL, ASKER, JOINED)], by=RUNNER)
    await ended_access.record_everything(db, ASKER.lower(), by="ops@example.test")
    await db.commit()
    await ended_access.record(db, [(LOCAL, ASKER, JOINED)], by=RUNNER)
    await db.commit()
    assert (await _row(db)).member_since is None


async def test_looking_at_one_person_now_starts_nobody_elses_work(store, role, audits) -> None:
    """Somebody whose role is still being taken would be judged by the role they are about to lose."""
    db = await world()
    await ended_access.record_everything(db, ASKER.lower(), by="ops@example.test")
    await db.commit()
    await ended_access.sweep(maker(db), "somebody@example.test")
    assert (await _row(db, EVERYTHING)).attempts == 0


async def test_a_taken_role_says_nothing_about_another_persons_removal(store, role, audits) -> None:
    db = await world()
    await ended_access.record(db, [(LOCAL, ASKER, JOINED)], by=RUNNER)
    await ended_access.record_everything(db, "somebody@example.test", by="ops@example.test")
    await db.commit()
    assert (await _row(db)).member_since == JOINED


async def test_two_people_who_lose_their_role_on_one_cluster_both_lose_their_keys(store, role, audits, clock) -> None:
    """The first one's work on the cluster says nothing about the second one's keys."""
    db = await world()
    for who, key in ((ASKER, "oak_first"), ("somebody@example.test", "oak_second")):
        store.key(key, "lab", by=who)
        await ended_access.record_everything(db, who, by="ops@example.test")
        await db.commit()
        role["now"] = Role.TENANT
        clock.ahead += LAST_LOOK * 2
        await _swept(db)
        assert store.revoked(key), who


async def test_a_finished_removal_is_not_taken_up_again(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    await _removed(db)
    for _look in range(len(ended_access.LOOK_AGAIN_AFTER) + 1):
        await _swept(db)
        clock.ahead += LAST_LOOK * 2
    done = await _row(db)
    assert done.state == DONE
    looks = done.attempts
    await _swept(db)
    assert (await _row(db)).attempts == looks


async def test_a_certificate_on_a_cluster_that_is_no_longer_registered_is_not_reported_as_ended(
    store, role, audits, clock,
) -> None:
    db = await world()
    await _joined(db)
    store.certificate("cert_theirs", "lab")
    store.away.add("lab")
    store.registered.remove("lab")
    await _removed(db)
    await _swept(db)
    assert f"{CERTIFICATES}/cert_theirs/metadata" in store.records, "nothing else says which certificate it was"
    assert [e.reason for e in await user_groups.list_ended_access(admin(), db)] == ["cluster_unregistered"]
    assert [row for row in audits if row["action"] == "user.ssh_key.delete"] == []


async def test_another_persons_open_removal_does_not_stand_in_for_theirs(store, role, audits) -> None:
    db = await world()
    await _joined(db, who="somebody@example.test")
    await _removed(db, who="somebody@example.test")
    store.key("oak_theirs", "lab")
    await ended_access.record_everything(db, ASKER, by="ops@example.test")
    await db.commit()
    role["now"] = Role.TENANT
    await ended_access.sweep(maker(db), ASKER.lower())
    await _swept(db)
    assert store.revoked("oak_theirs")


async def test_their_add_ons_are_looked_at_even_where_no_cluster_was_lost(
    store, role, audits, hub, authentik, monkeypatch,  # noqa: F811
) -> None:
    db = await world()
    db.add(Organization(id=9, name="Without a cluster", slug="without", source="local", created_by="z@example.test"))
    await db.commit()
    await _joined(db, 9)
    looked: List[Optional[int]] = []

    async def look(_maker: Any, lost: Any) -> Any:
        looked.append(lost.organization_id)
        return ended_access._Outcome(DONE)

    monkeypatch.setattr(ended_access, "_suspend_own_add_ons", look)
    await _removed(db, 9)
    await _swept(db)
    assert looked == [9]
    await ended_access.record_everything(db, ASKER, by="ops@example.test")
    await db.commit()
    assert await ended_access.sweep(maker(db), ASKER.lower()) == 2, "the removal that is still watched comes along"
    assert looked == [9, 9, None], "a taken role ends them in every organization"


# ── an Administrator takes the role ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("how", ["created", "registered", "own-name"])
@pytest.mark.parametrize("taken", ["removed", "made-a-tenant"])
async def test_without_a_role_nothing_they_made_stays_whatever_they_still_hold(
    store, role, audits, hub, authentik, clock, how, taken,  # noqa: F811
) -> None:
    db = await world()
    cluster = "alone" if how == "own-name" else "lab"
    if how == "created":
        (await db.get(Organization, LOCAL)).created_by = ASKER.lower()
    else:
        (await db.execute(
            select(OrganizationCluster).where(OrganizationCluster.cluster_id == cluster)
        )).scalar_one().registered_by = ASKER.lower()
    await db.commit()
    store.key("oak_theirs", cluster)
    store.key("oak_colleague", cluster, by=RUNNER)
    store.certificate("cert_theirs", cluster)
    if taken == "removed":
        await user_groups.remove_user_from_all(ASKER, admin(), db)
    else:
        body = user_groups.AssignRoleRequest.model_construct(user_email=ASKER, role="tenant", organization_id=SECOND)
        await user_groups.assign_user_role(body, admin(), db)
    role["now"], clock.ahead = Role.TENANT, ended_access.ROLE_CHANGE_FOLLOWS + timedelta(seconds=1)
    await _swept(db)
    assert store.revoked("oak_theirs") and store.on_the_cluster == []
    assert store.opens("oak_colleague") == [cluster]


async def _role_taken(db: Any) -> None:
    await ended_access.record_everything(db, ASKER, by="ops@example.test")
    await db.commit()
    await ended_access.sweep(maker(db), ASKER.lower())


@pytest.fixture
def lowered(monkeypatch: pytest.MonkeyPatch) -> Any:
    """An edition that remembers which role a person had. `lowered(Role.TENANT, at)` adds one."""
    history: List[Any] = []

    async def lowest_role_since(email: str, since: datetime) -> Optional[Role]:
        assert email == ASKER.lower()
        roles = [was for was, at in history if at >= since]
        return min(roles, key=ROLE_HIERARCHY.__getitem__) if roles else None

    use_edition(Edition(name="other", lowest_role_since=lowest_role_since))
    yield lambda was, at: history.append((was, at))
    use_edition(None)


@pytest.mark.parametrize("looked", [True, False], ids=["cluster was away", "nobody had looked yet"])
async def test_a_role_given_back_before_the_work_was_done_gives_nothing_back(
    store, role, audits, clock, lowered, looked,
) -> None:
    """By the time the work is done they are a partner again."""
    db = await world()
    await _joined(db)
    before = (ended_access.now() - timedelta(days=1)).isoformat()
    store.key("oak_old", "lab", created_at=before)
    store.key("oak_empty", created_at=before)
    store.key("oak_unknown_age", "lab")
    store.certificate("cert_old", "lab", created_at=before)
    store.away = {"lab"}
    role["now"] = Role.TENANT
    lowered(Role.TENANT, ended_access.now() + timedelta(seconds=1))
    await ended_access.record_everything(db, ASKER, by="ops@example.test")
    await db.commit()
    if looked:
        await ended_access.sweep(maker(db), ASKER.lower())
    assert store.on_the_cluster == ["cert_old"]

    role["now"] = Role.PARTNER
    clock.ahead = timedelta(minutes=5)
    after = ended_access.now().isoformat()
    store.key("oak_new", "lab", created_at=after)
    store.certificate("cert_new", "lab", created_at=after)
    store.away = set()
    await _swept(db)
    assert store.on_the_cluster == ["cert_new"] and store.opens("oak_new") == ["lab"]
    assert all(store.revoked(key) for key in ("oak_old", "oak_empty", "oak_unknown_age"))


async def test_a_role_only_lowered_to_partner_and_raised_again_keeps_what_a_partner_could_make(
    store, role, audits, clock, lowered,
) -> None:
    db = await world()
    await _joined(db)
    before = (ended_access.now() - timedelta(days=1)).isoformat()
    store.key("oak_lab", "lab", created_at=before)
    store.key("oak_elsewhere", "sold", created_at=before)
    lowered(Role.PARTNER, ended_access.now() + timedelta(seconds=1))
    await ended_access.record_everything(db, ASKER, by="ops@example.test")
    await db.commit()
    role["now"] = Role.ADMIN
    clock.ahead = timedelta(minutes=5)
    await _swept(db)
    assert store.opens("oak_lab") == ["lab"] and store.revoked("oak_elsewhere")


async def test_a_removal_from_one_organization_does_not_ask_what_role_they_once_had(
    store, role, audits, lowered,
) -> None:
    """Only what happened since the removal counts: an old demotion ended what it had to end then."""
    db = await world()
    await _joined(db)
    await _joined(db, SECOND)
    db.add(OrganizationCluster(organization_id=SECOND, cluster_id="lab", registered_by=RUNNER))
    await db.commit()
    store.key("oak_old", "lab", created_at=(ended_access.now() - timedelta(days=9)).isoformat())
    lowered(Role.TENANT, ended_access.now() - timedelta(days=5))
    await _removed(db)
    await _swept(db)
    assert store.opens("oak_old") == ["lab"], "the other organization still gives it to them"


async def test_a_taken_role_does_not_wait_for_an_earlier_removal_that_is_still_watched(store, role, audits) -> None:
    """Removed, looked at once, let in again: that row stays open for its later looks."""
    db = await world()
    await _joined(db)
    await _removed(db)
    await _swept(db)
    assert (await _row(db)).state == WAITING
    await _joined(db)
    store.key("oak_new", "lab")
    store.certificate("cert_new", "lab")
    role["now"] = Role.TENANT
    await _role_taken(db)
    assert store.revoked("oak_new") and store.on_the_cluster == []


async def test_a_key_that_opens_no_cluster_yet_ends_with_the_role(store, role, audits) -> None:
    """Whoever gives it a cluster later would give that cluster to the person who left."""
    db = await world()
    role["now"] = Role.TENANT
    store.key("oak_empty")
    store.key("oak_empty_colleague", by=RUNNER)
    store.key("oak_handed_over", shown_to=RUNNER)
    await _role_taken(db)
    assert store.revoked("oak_empty")
    assert not store.revoked("oak_empty_colleague") and not store.revoked("oak_handed_over")
    [row] = [row for row in audits if row["action"] == "integration.api_key.revoke"]
    assert row["target_id"] == "oak_empty" and row["details"]["member"] == ASKER.lower()
    assert "cluster_id" not in row["details"], "it was about no cluster"


@pytest.mark.parametrize("now_is", [Role.PARTNER, Role.ADMIN])
async def test_whoever_may_still_make_an_empty_key_keeps_it(store, role, audits, now_is) -> None:
    db = await world()
    role["now"] = now_is
    store.key("oak_empty")
    await _role_taken(db)
    assert not store.revoked("oak_empty")


async def test_leaving_one_organization_does_not_end_an_empty_key(store, role, audits) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_empty")
    await _removed(db)
    await _swept(db)
    assert not store.revoked("oak_empty")


async def test_an_empty_key_that_connects_an_organization_is_named_and_kept(store, role, audits, hub, clock) -> None:  # noqa: F811
    db = await world()
    role["now"] = Role.TENANT
    store.key("oak_one")
    await _role_taken(db)
    clock.ahead = ended_access.ROLE_CHANGE_FOLLOWS + timedelta(seconds=1)
    await _swept(db)
    assert not store.revoked("oak_one")
    assert (await _row(db, EVERYTHING)).state == KEPT


@pytest.mark.parametrize("trouble", ["role", "store"])
async def test_an_empty_key_that_could_not_be_ended_is_tried_again(store, role, audits, monkeypatch, clock, trouble) -> None:
    db = await world()
    role["now"] = None if trouble == "role" else Role.TENANT
    store.key("oak_empty")
    write = integrations._write_revoked
    if trouble == "store":
        async def refused(*_args: Any) -> None:
            raise VaultClientError("Vault write failed: 503", status_code=503)
        monkeypatch.setattr(integrations, "_write_revoked", refused)
    await _role_taken(db)
    row = await _row(db, EVERYTHING)
    assert row.state == WAITING and not store.revoked("oak_empty")
    assert row.reason == (ended_access.ROLE_UNKNOWN if trouble == "role" else ended_access.KEY_STORE_UNAVAILABLE)
    monkeypatch.setattr(integrations, "_write_revoked", write)
    role["now"] = Role.TENANT
    clock.ahead = timedelta(minutes=2)
    await _swept(db)
    assert store.revoked("oak_empty")


async def test_a_role_that_could_not_be_taken_is_looked_at_again_on_the_next_try(
    store, role, audits, hub, authentik, clock,  # noqa: F811
) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_theirs", "lab")
    role["now"], authentik.confirms = Role.ADMIN, False
    with pytest.raises(HTTPException) as failed:
        await user_groups.remove_user_from_all(ASKER, admin(), db)
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert failed.value.status_code == 502 and store.opens("oak_theirs") == ["lab"]
    role["now"], authentik.confirms = Role.TENANT, True
    await user_groups.remove_user_from_all(ASKER, admin(), db)
    clock.ahead = LAST_LOOK * 4
    await _swept(db)
    assert store.revoked("oak_theirs")


async def test_a_partner_who_removes_somebody_looks_at_their_own_organizations_only(
    store, role, audits, hub, authentik,  # noqa: F811
) -> None:
    db = await world()
    await _joined(db, role="member")
    await user_groups.remove_user_from_all(ASKER, user(RUNNER), db)
    rows = (await db.execute(select(AccessEnding.organization_id))).scalars().all()
    assert set(rows) == {LOCAL}


async def test_starting_one_person_over_leaves_everybody_elses_work_alone(store) -> None:
    db = await world()
    for who in (ASKER, RUNNER, ASKER):
        await ended_access.record_everything(db, who, by="ops@example.test")
    rows = (await db.execute(select(AccessEnding.user_email))).scalars().all()
    assert sorted(rows) == sorted([ASKER.lower(), RUNNER])


@pytest.mark.parametrize("reading,expected", [
    (RoleReading(frozenset({Role.ADMIN, Role.TENANT}), "read"), Role.ADMIN),
    (RoleReading(frozenset({Role.PARTNER, Role.TENANT}), "read"), Role.PARTNER),
    (RoleReading(frozenset({Role.TENANT}), "read", False), Role.TENANT),
    (RoleReading(None, "user_not_found"), Role.TENANT),
    (RoleReading(None, "user_inactive"), Role.TENANT),
    (RoleReading(None, "email_ambiguous"), Role.TENANT),
    (RoleReading(None, "authentik_not_configured"), Role.PARTNER),
    (RoleReading(None, "http_503"), None),
])
async def test_what_each_answer_about_a_role_means(monkeypatch, reading, expected) -> None:
    async def read_current_roles(_email: str) -> RoleReading:
        return reading

    monkeypatch.setattr(
        authentik_sync, "get_authentik_sync", lambda: SimpleNamespace(read_current_roles=read_current_roles)
    )
    assert await maker_rights.role_now(ASKER) == expected


async def test_a_key_somebody_else_rotated_is_not_theirs_any_more(store, role, audits) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_taken_over", "lab", shown_to=RUNNER)
    store.key("oak_they_rotated", "lab", by=RUNNER, shown_to=ASKER.upper())
    await _removed(db)
    await _swept(db)
    assert store.opens("oak_taken_over") == ["lab"], "the secret they knew stopped at the rotation"
    assert store.revoked("oak_they_rotated"), "they were the last person shown this secret"


async def test_an_add_on_credential_and_a_key_that_is_already_off_are_left_as_they_are(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_add_on", "lab", app_type="extension", extension_install_id=7)
    store.key("oak_off", "lab", is_active=False)
    store.key("oak_expired", "lab", expires_at="2020-01-01T00:00:00+00:00")
    before = {key: dict(record) for key, record in store.records.items()}
    await _removed(db)
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert store.records == before and (await _row(db)).state == DONE


# ── what stays, and says so ───────────────────────────────────────────────────────────────────

async def test_the_connection_to_orcahub_stays_until_its_secret_is_replaced(store, role, audits, hub, clock) -> None:  # noqa: F811
    db = await world()
    await _sells(db)
    await _joined(db, SYNCED)
    store.key("oak_one", "synced")
    store.key("oak_plain", "synced")
    await _removed(db, SYNCED)
    await _swept(db)
    assert store.opens("oak_one") == ["synced"], "ending it stops sales and the member sync of everybody"
    assert store.revoked("oak_plain")
    row = await _row(db, "synced")
    assert (row.state, row.reason, row.kept_keys) == (
        KEPT, ended_access.CONNECTION_KEY, '{"here": ["oak_one name"], "elsewhere": []}'
    )

    store.rotated("oak_one", by=RUNNER)
    clock.ahead = LAST_LOOK + timedelta(seconds=1)
    await _swept(db)
    row = await _row(db, "synced")
    assert (row.state, row.kept_keys) == (DONE, None) and store.opens("oak_one") == ["synced"]


@pytest.mark.parametrize("grants", [(), ("alone",), ("synced", "alone")])
async def test_a_connection_key_is_named_whatever_clusters_it_opens(store, role, audits, hub, clock, grants) -> None:  # noqa: F811
    """With its secret somebody who was removed could add themselves again through the member sync."""
    db = await world()
    await _sells(db)
    await _joined(db, SYNCED)
    store.key("oak_one", *grants)
    store.key("oak_two", *grants, by=RUNNER)
    await _removed(db, SYNCED)
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert store.opens("oak_one") == list(grants)
    for who in (admin(), user("synced-runner@example.test")):
        entries = await user_groups.list_ended_access(who, db)
        assert [(e.state, e.reason, e.keys) for e in entries] == [(KEPT, "connection_key", ["oak_one name"])]
    store.rotated("oak_one", by=RUNNER)
    clock.ahead += ended_access.KEPT_CHECK + timedelta(seconds=1)
    await _swept(db)
    assert await user_groups.list_ended_access(admin(), db) == []


async def test_a_connection_key_is_named_although_the_cluster_is_theirs_elsewhere(store, role, audits, hub) -> None:  # noqa: F811
    db = await world()
    db.add(OrganizationCluster(organization_id=LOCAL, cluster_id="synced", registered_by=RUNNER))
    await _joined(db)
    await _joined(db, SYNCED)
    store.key("oak_one", "synced")
    await _removed(db, SYNCED)
    await _swept(db)
    assert store.opens("oak_one") == ["synced"], "LOCAL gives them this cluster too"
    assert [e.keys for e in await user_groups.list_ended_access(admin(), db)] == [["oak_one name"]]


@pytest.mark.parametrize("bought", ["still", "given-up", "never"])
async def test_only_who_may_rotate_a_connection_key_reads_its_name(store, role, audits, hub, clock, bought) -> None:  # noqa: F811
    """Without a sale by this key nothing proves that it is not the key of somebody who sold to them."""
    db = await world()
    if bought != "never":
        db.add(OrganizationCluster(organization_id=SYNCED, cluster_id="lab", registered_by=None))
    await _joined(db, SYNCED)
    store.key("oak_one")
    await _removed(db, SYNCED)
    if bought == "given-up":
        assert await OrganizationService(db).unbind_cluster(SYNCED, "lab")
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert [e.keys for e in await user_groups.list_ended_access(admin(), db)] == [["oak_one name"]]
    assert await user_groups.list_ended_access(user(SYNCED_RUNNER), db) == []


async def test_a_seller_that_also_bought_a_cluster_reads_the_name_of_its_own_key(store, role, audits, hub) -> None:  # noqa: F811
    db = await world()
    await _sells(db)
    db.add(OrganizationCluster(organization_id=SYNCED, cluster_id="sold", registered_by=None))
    await _joined(db, SYNCED)
    store.key("oak_one")
    await _removed(db, SYNCED)
    await _swept(db)
    assert [e.keys for e in await user_groups.list_ended_access(user(SYNCED_RUNNER), db)] == [["oak_one name"]]


@pytest.mark.parametrize("place", ["none", "member", "partner", "partner-of-a-buyer", "partner-of-a-buyer-that-gave-it-up"])
async def test_a_removal_also_names_a_key_that_connects_another_organization(store, role, audits, hub, place) -> None:  # noqa: F811
    """Its secret writes the roster of an organization they do not run."""
    db = await world()
    await _joined(db)
    if place.startswith("partner-of-a-buyer"):
        await _sells(db)
        await _joined(db, 9)
        if place.endswith("gave-it-up"):  # Nothing proves the seller's home any more.
            assert await OrganizationService(db).unbind_cluster(9, "synced")
    elif place != "none":
        await _joined(db, SYNCED, role=place)
    store.key("oak_one", "lab")
    await _removed(db)
    await _swept(db)
    assert [e.keys for e in await user_groups.list_ended_access(admin(), db)] == (
        [] if place == "partner" else [["oak_one name"]]
    )
    assert await user_groups.list_ended_access(user(RUNNER), db) == []


@pytest.mark.parametrize("why", ["let-in-again", "administrator", "their-role-is-unreadable", "another-persons", "revoked"])
async def test_when_a_connection_key_is_nobodys_trouble(store, role, audits, hub, clock, why) -> None:  # noqa: F811
    db = await world()
    await _joined(db, SYNCED)
    store.key("oak_one", by=RUNNER if why == "another-persons" else ASKER, is_revoked=why == "revoked")
    await _removed(db, SYNCED)
    if why == "let-in-again":
        await _joined(db, SYNCED)
    role["now"] = {"administrator": Role.ADMIN, "their-role-is-unreadable": None}.get(why, Role.PARTNER)
    await _swept(db)
    row = await _row(db, EVERYTHING)
    assert row.kept_keys is None
    assert row.reason == (ended_access.ROLE_UNKNOWN if why == "their-role-is-unreadable" else None)


async def test_a_member_again_is_not_a_partner_again(store, role, audits, hub) -> None:  # noqa: F811
    db = await world()
    await _joined(db, SYNCED)
    store.key("oak_one")
    await _removed(db, SYNCED)
    await _joined(db, SYNCED, role="member")
    await _swept(db)
    assert (await _row(db, EVERYTHING)).state == KEPT


async def test_a_taken_role_names_every_connection_key_they_know(store, role, audits, hub, authentik, clock) -> None:  # noqa: F811
    db = await world()
    store.key("oak_one", "alone")
    store.key("oak_plain", "alone")
    await user_groups.remove_user_from_all(ASKER, admin(), db)
    role["now"], clock.ahead = Role.TENANT, LAST_LOOK * 2
    await _swept(db)
    assert store.opens("oak_one") == [] and not store.revoked("oak_one") and store.revoked("oak_plain")
    entries = await user_groups.list_ended_access(admin(), db)
    assert [(e.organization_id, e.state, e.keys) for e in entries] == [(None, KEPT, ["oak_one name"])]


async def test_a_partner_row_without_the_role_does_not_vouch_for_a_connection_key(store, role, audits, clock) -> None:
    """The row can outlive the role, and whoever has no Partner role runs nothing."""
    db = await world()
    await _joined(db, SYNCED)
    store.key("oak_one", "synced")
    await ended_access.record_everything(db, ASKER, by="ops@example.test")
    await db.commit()
    role["now"], clock.ahead = Role.TENANT, LAST_LOOK * 2
    await _swept(db)
    row = await _row(db, EVERYTHING)
    assert (row.state, row.reason) == (KEPT, ended_access.CONNECTION_KEY)


@pytest.mark.parametrize("what", ["an-add-on", "one-key"])
async def test_what_is_not_about_a_cluster_is_asked_again_too(store, role, audits, monkeypatch, what) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_unknown", "lab", by=RUNNER)

    async def no_answer(*_args: Any) -> Any:
        return ended_access._Outcome(WAITING, ended_access.ROLE_UNKNOWN)

    if what == "an-add-on":
        monkeypatch.setattr(ended_access, "_suspend_own_add_ons", no_answer)
    else:
        store.unreadable = "oak_unknown"
    await _removed(db)
    await _swept(db)
    row = await _row(db, EVERYTHING)
    assert row.state == WAITING
    assert row.reason == (ended_access.ROLE_UNKNOWN if what == "an-add-on" else ended_access.KEY_STORE_UNAVAILABLE)


async def test_a_certificate_that_could_not_be_ended_is_tried_again(store, role, audits, monkeypatch, clock) -> None:
    db = await world()
    await _joined(db)
    store.certificate("cert_theirs", "lab")

    def broken(*_args: Any) -> None:
        raise RuntimeError("something nobody expected")

    working = my_keys.delete_key_from_vault
    monkeypatch.setattr(my_keys, "delete_key_from_vault", broken)
    await _removed(db)
    await _swept(db)
    row = await _row(db)
    assert (row.state, row.reason) == (WAITING, ended_access.KEY_STORE_UNAVAILABLE)
    monkeypatch.setattr(my_keys, "delete_key_from_vault", working)
    store.on_the_cluster[:] = ["cert_theirs"]  # The stand-in counts it once, a server answers "gone" twice.
    clock.ahead = timedelta(minutes=2)
    await _swept(db)
    assert f"{CERTIFICATES}/cert_theirs/metadata" not in store.records


async def test_a_connection_key_of_another_organization_only_loses_this_cluster(store, role, audits) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_one", "synced", "lab")
    await _removed(db)
    await _swept(db)
    assert store.opens("oak_one") == ["synced"]


# ── a removal is judged by what was true when it happened ─────────────────────────────────────

@pytest.mark.parametrize("ends", ["lowered", "removed-but-registered-it", "let-in-again-then-lowered"])
async def test_an_older_certificate_goes_with_the_last_organization_they_ran(store, role, audits, hub, clock, ends) -> None:  # noqa: F811
    """It opens the whole server, so being a member somewhere, or having registered it, is not enough."""
    db = await world()
    await _joined(db, at=datetime(2026, 1, 1))
    store.certificate("cert_theirs", "lab", created_at="2026-02-01T00:00:00+00:00")
    if ends == "let-in-again-then-lowered":
        store.away.add("lab")
        await _removed(db)
        await _swept(db)
        await _joined(db)
        store.away.clear()
        clock.ahead = LAST_LOOK * 2
        await _swept(db)
        home = LOCAL
    else:
        db.add(OrganizationCluster(
            organization_id=SECOND, cluster_id="lab", registered_by=OTHER_RUNNER if ends == "lowered" else ASKER,
        ))
        assert await OrganizationService(db).unbind_cluster(LOCAL, "lab")
        await _joined(db, SECOND, at=datetime(2026, 3, 1))
        await _removed(db)
        await _swept(db)
        home = SECOND
    assert store.on_the_cluster == ["cert_theirs"], "they run an organization that holds it"
    if ends == "removed-but-registered-it":
        await _removed(db, home)
    else:
        await OrganizationService(db).update_member_role(home, ASKER, "member", RUNNER)
    await _swept(db)
    assert store.on_the_cluster == []


@pytest.mark.parametrize("holds", ["partner", "creator", "registered-it-alone", "member", "bought-it", "deactivated"])
async def test_who_runs_a_cluster_and_not_only_reaches_it(holds) -> None:
    db = await world()
    who, organization = ASKER.lower(), SYNCED if holds == "bought-it" else SECOND
    db.add(OrganizationCluster(
        organization_id=None if holds == "registered-it-alone" else organization, cluster_id="edge",
        registered_by={"registered-it-alone": ASKER, "bought-it": None}.get(holds, OTHER_RUNNER),
    ))
    # Somebody else's own cluster is no reason for anybody.
    db.add(OrganizationCluster(organization_id=None, cluster_id="theirs-alone", registered_by=OTHER_RUNNER))
    if holds == "creator":
        (await db.get(Organization, SECOND)).created_by = ASKER
    elif holds != "registered-it-alone":
        await _joined(db, organization, role="member" if holds == "member" else "partner")
    if holds == "deactivated":
        (await db.get(Organization, SECOND)).is_active = False
    await db.commit()
    runs = await maker_rights.reaches_as_a_partner(db, who, "edge", running=True)
    assert runs == (holds in ("partner", "creator", "registered-it-alone"))
    assert not await maker_rights.reaches_as_a_partner(db, who, "theirs-alone", running=True)


async def test_a_buyer_cannot_reach_older_keys_by_giving_the_cluster_up_after_the_removal(
    store, role, audits, hub, authentik, clock,  # noqa: F811
) -> None:
    db = await world()
    db.add(OrganizationCluster(organization_id=SYNCED, cluster_id="lab", registered_by=None))
    await db.commit()
    store.key("oak_before", "lab", created_at=LONG_AGO)
    store.certificate("cert_before", "lab", created_at=LONG_AGO)
    await _joined(db, SYNCED, role="member", at=JOINED)
    store.key("oak_since", "lab", created_at="2026-12-01T00:00:00+00:00")
    await user_groups.remove_user_from_all(ASKER, user(SYNCED_RUNNER), db)
    assert await OrganizationService(db).unbind_cluster(SYNCED, "lab")
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert store.opens("oak_before") == ["lab"] and store.on_the_cluster == ["cert_before"]
    assert store.revoked("oak_since")


async def test_leaving_a_buyer_twice_is_still_leaving_a_buyer(store, role, audits) -> None:
    db = await world()
    for _time in range(2):
        await ended_access._write(db, {("lab", ASKER.lower(), LOCAL): (JOINED, True)}, by=RUNNER, at=ended_access.now(), wait=timedelta())
    await db.commit()
    assert (await _row(db)).only_bought is True


@pytest.mark.parametrize("held_first", [True, False])
async def test_a_removal_from_a_real_holder_is_not_softened_by_a_later_one(store, role, audits, held_first) -> None:
    db = await world()
    rows = [{(("lab", ASKER.lower(), LOCAL)): (JOINED, bought)} for bought in ((False, True) if held_first else (True, False))]
    for row in rows:
        await ended_access._write(db, row, by=RUNNER, at=ended_access.now(), wait=timedelta())
    await db.commit()
    assert (await _row(db)).only_bought is False
    (await _row(db)).state = DONE
    await ended_access._write(db, {("lab", ASKER.lower(), LOCAL): (JOINED, True)}, by=RUNNER, at=ended_access.now(), wait=timedelta())
    await db.commit()
    assert (await _row(db)).only_bought is True, "a finished removal has no say"


@pytest.mark.parametrize("deleted", [True, False])
async def test_an_organization_deleted_after_a_removal_is_not_a_taken_role(store, role, audits, hub, clock, deleted) -> None:  # noqa: F811
    db = await world()
    await _joined(db, role="member", at=datetime(2026, 1, 1))
    store.key("oak_elsewhere", "alone", created_at=LONG_AGO)
    store.certificate("cert_elsewhere", "alone", created_at=LONG_AGO)
    await _joined(db, SECOND, role="member", at=JOINED)
    store.key("oak_there", "sold", created_at="2026-12-01T00:00:00+00:00")
    await _removed(db, SECOND)
    if deleted:
        # What the foreign key does when the organization goes.
        await db.execute(update(AccessEnding).where(AccessEnding.organization_id == SECOND).values(organization_id=None))
        for model in (OrganizationCluster, OrganizationMember):
            await db.execute(delete(model).where(model.organization_id == SECOND))
        await db.execute(delete(Organization).where(Organization.id == SECOND))
        await db.commit()
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert store.opens("oak_elsewhere") == ["alone"] and store.on_the_cluster == ["cert_elsewhere"]
    assert store.revoked("oak_there"), "what that organization gave still ends"


async def test_a_removal_whose_organization_is_gone_does_not_hide_a_taken_role(store, role, audits, clock) -> None:
    db = await world()
    store.key("oak_theirs", "lab", created_at=LONG_AGO)
    db.add(AccessEnding(
        cluster_id="lab", user_email=ASKER.lower(), organization_id=None, member_since=JOINED, only_bought=True,
        requested_by=RUNNER, requested_at=ended_access.now(), state=WAITING, next_attempt_at=ended_access.now() + timedelta(days=1),
    ))
    await db.commit()
    lost = ended_access._Lost(
        1, "lock", EVERYTHING, ASKER.lower(), None, "ops@example.test", ended_access.now(), None, False
    )
    await ended_access._find_everything(maker(db), lost, ended_access._read_stores())
    rows = (await db.execute(select(AccessEnding).where(AccessEnding.cluster_id == "lab"))).scalars().all()
    assert sorted(row.member_since is None for row in rows) == [False, True]


# ── what cannot be ended now ──────────────────────────────────────────────────────────────────

async def test_a_cluster_that_is_away_is_asked_again(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_theirs", "lab")
    store.certificate("cert_theirs", "lab")
    store.away.add("lab")
    await _removed(db)
    await _swept(db)
    row = await _row(db)
    assert (row.state, row.reason) == (WAITING, ended_access.CLUSTER_UNREACHABLE)
    assert store.revoked("oak_theirs"), "the key does not wait for the cluster"
    store.away.clear()
    await _swept(db)
    assert store.on_the_cluster == ["cert_theirs"], "not before its time"
    clock.ahead = timedelta(seconds=ended_access.BACKOFF[0] + 1)
    await _swept(db)
    assert store.on_the_cluster == []


async def test_a_role_nobody_can_read_ends_nothing_and_is_asked_again(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_theirs", "lab")
    role["now"] = None
    await _removed(db)
    await _swept(db)
    assert store.opens("oak_theirs") == ["lab"]
    assert (await _row(db)).reason == ended_access.ROLE_UNKNOWN
    role["now"], clock.ahead = Role.PARTNER, timedelta(seconds=ended_access.BACKOFF[0] + 1)
    await _swept(db)
    assert store.revoked("oak_theirs")


@pytest.mark.parametrize("trouble", ["store", "one-key", "one-certificate"])
async def test_a_key_store_that_does_not_answer_is_never_read_as_finished(store, role, audits, clock, trouble) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_theirs", "lab")
    store.key("oak_unknown", "lab")
    store.certificate("cert_unknown", "lab")
    if trouble == "store":
        store.down = True
    else:
        store.unreadable = "oak_unknown" if trouble == "one-key" else "cert_unknown"
    await _removed(db)
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    row = await _row(db)
    assert (row.state, row.reason) == (WAITING, ended_access.KEY_STORE_UNAVAILABLE)
    assert store.revoked("oak_theirs") == (trouble != "store"), "what can be read ends now"


async def test_a_key_whose_record_is_gone_does_not_keep_it_waiting(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    store.records[f"{KEYS}/oak_gone/other"] = {}
    store.records[f"{CERTIFICATES}/cert_gone/other"] = {}
    await _removed(db)
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert (await _row(db)).state == DONE


async def test_what_an_open_session_still_makes_ends_at_the_next_look(store, role, audits, clock) -> None:
    """The session keeps the role it was opened with until its token ends, an hour where nobody changed it."""
    db = await world()
    await _joined(db)
    await _removed(db)
    for number, look in enumerate(ended_access.LOOK_AGAIN_AFTER):
        await _swept(db)
        assert (await _row(db)).state == WAITING
        store.key(f"oak_late_{number}", "lab")
        store.certificate(f"cert_late_{number}", "lab")
        clock.ahead = look + timedelta(seconds=1)
        await _swept(db)
        assert store.revoked(f"oak_late_{number}") and store.on_the_cluster == []
    assert (await _row(db)).state == DONE and LAST_LOOK > timedelta(hours=1)


async def test_the_page_is_silent_while_only_the_later_looks_are_left(store, role, audits) -> None:
    db = await world()
    await _joined(db)
    await _removed(db)
    before = await user_groups.list_ended_access(admin(), db)
    await _swept(db)
    assert [sorted(entry.clusters) for entry in before] == [["lab", "shared"]]
    assert await user_groups.list_ended_access(admin(), db) == []


async def test_somebody_let_in_again_keeps_what_they_make_next(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    await _removed(db)
    await _joined(db)
    store.key("oak_new", "lab")
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert store.opens("oak_new") == ["lab"]


async def test_an_answer_about_an_older_removal_does_not_finish_a_newer_one(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    await _removed(db)
    [lost] = [row for row in await ended_access._claim(maker(db), None) if row.cluster_id == "lab"]
    await _joined(db)
    await _removed(db)
    clock.ahead = LAST_LOOK * 2
    await ended_access._settle(maker(db), lost, ended_access._Outcome(DONE))
    row = await _row(db)
    assert (row.state, row.attempts) == (WAITING, 0)


async def test_a_key_that_stays_is_narrowed_at_once(store, role, audits, monkeypatch) -> None:
    """The limit of a key is remembered for a while, and the one from before the change is wider."""
    from app.services import key_party_bound

    told: List[str] = []
    monkeypatch.setattr(key_party_bound, "_publish_change", told.append)
    monkeypatch.setattr(key_party_bound, "_bounds", {(ASKER.lower(), at, ""): (0.0, 0.0, None) for at in ("lab", "edge")})
    db = await world()
    await _joined(db)
    store.down = True  # The key store has no say in it.
    await _removed(db)
    await _swept(db)
    assert [at for _who, at, _key in key_party_bound._bounds] == ["edge"]
    assert sorted(told) == ["lab", "shared"], "every other worker hears of it"


async def test_a_worker_that_died_gives_its_work_back(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    store.key("oak_theirs", "lab")
    await _removed(db)
    await ended_access._claim(maker(db), None)
    await _swept(db)
    assert store.opens("oak_theirs") == ["lab"], "another worker still has it"
    clock.ahead = ended_access.LEASE + timedelta(seconds=1)
    await _swept(db)
    assert store.revoked("oak_theirs")


async def test_a_key_that_changed_under_its_lock_is_not_revoked_blindly(store, role, audits) -> None:
    db = await world()
    store.key("oak_theirs", "lab", "shared")
    with pytest.raises(HTTPException) as refused:
        await integrations.revoke_key_for_a_removal(
            db, store, "oak_theirs", still=lambda now: ended_access._only_opens(now, ASKER.lower(), "lab"),
            details={}, organization_id=LOCAL,
        )
    assert refused.value.status_code == 409 and store.opens("oak_theirs") == ["lab", "shared"]
    store.key("oak_one", "synced")
    with pytest.raises(HTTPException) as refused:
        await integrations.revoke_key_for_a_removal(
            db, store, "oak_one", still=lambda _now: True, details={}, organization_id=SYNCED,
        )
    assert refused.value.status_code == 409 and not store.revoked("oak_one"), "it connects an organization"


# ── every way out ─────────────────────────────────────────────────────────────────────────────

async def _listed(db: Any, email: str, role: str = "PARTNER", action: str = "upsert") -> Any:
    return integrations.SyncMember(email=email, role=role, organization_id="ext-2", action=action)


async def _by_user_groups(db: Any) -> int:
    await user_groups.remove_user_from_all(ASKER, user("ops@example.test", "role_admin"), db)
    return LOCAL


async def _by_the_organization_page(db: Any) -> int:
    await _removed(db)
    return LOCAL


async def _by_a_lower_role_there(db: Any) -> int:
    await OrganizationService(db).update_member_role(LOCAL, ASKER, "member", RUNNER)
    return LOCAL


async def _by_a_lower_role_in_user_groups(db: Any) -> int:
    body = user_groups.AssignRoleRequest.model_construct(user_email=ASKER, role="tenant", organization_id=LOCAL)
    await user_groups.assign_user_role(body, user("ops@example.test", "role_admin"), db)
    return LOCAL


async def _by_orcahub_naming_them(db: Any) -> int:
    await integrations._upsert_synced_members(db, [await _listed(db, ASKER, action="remove")], "oak_one")
    return SYNCED


async def _by_orcahub_leaving_them_out(db: Any) -> int:
    organization = integrations.SyncOrganization(id="ext-2", name="Synced Team", slug="synced-team")
    await integrations._reconcile_synced_members(
        db, [organization], [await _listed(db, "synced-runner@example.test")], "oak_one", False)
    return SYNCED


async def _by_a_lower_role_in_orcahub(db: Any) -> int:
    await integrations._upsert_synced_members(db, [await _listed(db, ASKER, role="TENANT")], "oak_one")
    return SYNCED


@pytest.mark.parametrize("leave", [
    _by_user_groups, _by_the_organization_page, _by_a_lower_role_there, _by_a_lower_role_in_user_groups,
    _by_orcahub_naming_them, _by_orcahub_leaving_them_out, _by_a_lower_role_in_orcahub,
])
async def test_every_way_to_lose_a_cluster_is_recorded(store, role, audits, hub, authentik, leave) -> None:  # noqa: F811
    db = await world()
    await _joined(db)
    db.add(OrganizationMember(organization_id=SYNCED, user_email=ASKER, role="partner", invited_by=integrations.SYNC_INVITER))
    await db.commit()
    left = await leave(db)
    rows = (await db.execute(select(AccessEnding).where(AccessEnding.organization_id == left))).scalars().all()
    assert {row.cluster_id for row in rows} == ({"lab", "shared", EVERYTHING} if left == LOCAL else {"synced", EVERYTHING})
    assert {(row.user_email, row.state) for row in rows} == {(ASKER.lower(), WAITING)}


async def test_a_role_that_is_still_being_taken_is_waited_for(store, role, audits, hub, authentik, clock) -> None:  # noqa: F811
    db = await world()
    await _joined(db)
    store.key("oak_theirs", "lab")
    role["now"] = Role.ADMIN
    await ended_access.record(db, [(LOCAL, ASKER, ended_access.now())], by=RUNNER, role_change_follows=True)
    await db.commit()
    assert await ended_access.sweep(maker(db)) == 0, "another worker would still read them as an Administrator"
    role["now"] = Role.TENANT
    await db.execute(OrganizationMember.__table__.delete().where(OrganizationMember.user_email == ASKER))
    assert await ended_access.sweep(maker(db), ASKER.lower()) == 3, "the request says when its role change is through"
    assert store.revoked("oak_theirs")
    assert await ended_access.sweep(maker(db), ASKER.lower()) == 0, "each is new only once"


async def test_a_member_who_ran_nothing_leaves_no_work_when_their_role_changes(store, role, audits) -> None:
    db = await world()
    await _joined(db, role="viewer")
    await OrganizationService(db).update_member_role(LOCAL, ASKER, "member", RUNNER)
    assert (await db.execute(select(AccessEnding))).first() is None


async def test_finished_rows_leave_after_a_week(store, role, audits, clock) -> None:
    db = await world()
    await _joined(db)
    await _removed(db)
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    await ended_access.prune(maker(db))
    assert (await _row(db)).state == DONE
    clock.ahead += ended_access.KEEP_DONE
    await ended_access.prune(maker(db))
    assert (await db.execute(select(AccessEnding))).first() is None


async def test_a_grant_may_only_be_emptied_by_a_caller_that_says_so(store, role, audits) -> None:
    db = await world()
    store.key("oak_theirs", "lab")
    stale = lambda grant: grant["cluster_id"] == "lab"  # noqa: E731
    assert await key_grant_hygiene.apply_cleanup(db, store, "oak_theirs", stale, "cluster_deregistered") == []
    assert store.opens("oak_theirs") == ["lab"]


# ── what the page reads ───────────────────────────────────────────────────────────────────────

async def test_the_page_lists_what_has_not_ended_to_whoever_runs_the_organization(store, role, audits, hub) -> None:  # noqa: F811
    db = await world()
    await _sells(db)
    await _joined(db)
    await _joined(db, SYNCED)
    store.key("oak_one", "synced")
    store.certificate("cert_theirs", "lab")
    store.away.add("lab")
    await _removed(db)
    await _removed(db, SYNCED)
    await _swept(db)

    async def read(who: Any) -> List[tuple]:
        entries = await user_groups.list_ended_access(who, db)
        return [(e.organization_id, e.state, e.reason, tuple(e.clusters), tuple(e.keys)) for e in entries]

    lab = [(LOCAL, "waiting", "cluster_unreachable", ("lab",), ())]
    synced = [(SYNCED, "kept", "connection_key", ("synced",), ("oak_one name",))]
    everything = await read(user("ops@example.test", "role_admin"))
    assert sorted(everything, key=str) == sorted([*lab, *synced], key=str)
    assert await read(user(RUNNER)) == lab
    assert await read(user("synced-runner@example.test")) == synced
    assert await read(user(ASKER)) == [], "somebody who left reads nothing about it"


async def test_a_key_that_connects_another_organization_is_named_to_administrators_only(store, role, audits, hub) -> None:  # noqa: F811
    db = await world()
    await _joined(db)
    db.add(OrganizationCluster(organization_id=SYNCED, cluster_id="lab", registered_by="synced-runner@example.test"))
    await db.commit()
    store.key("oak_one", "lab")
    await _removed(db)
    await _swept(db)
    assert store.opens("oak_one") == ["lab"]

    async def named(who: Any) -> List[List[str]]:
        return [entry.keys for entry in await user_groups.list_ended_access(who, db) if entry.state == KEPT]

    assert await named(admin()) == [["oak_one name"]]
    assert await named(user(RUNNER)) == [], "it says what another organization uses"


async def test_a_key_is_named_once_however_many_organizations_they_left(store, role, audits, hub, clock) -> None:  # noqa: F811
    db = await world()
    for organization in (LOCAL, SECOND):
        await _joined(db, organization)
    store.key("oak_one", "lab")
    store.key("oak_two", by=RUNNER)
    for organization in (LOCAL, SECOND):
        await _removed(db, organization)
    clock.ahead = LAST_LOOK * 2
    await _swept(db)
    assert [e.keys for e in await user_groups.list_ended_access(admin(), db)] == [["oak_one name"]]


async def test_each_organization_reads_about_its_own_removal(store, role, audits, hub) -> None:  # noqa: F811
    db = await world()
    await _joined(db)
    await _joined(db, SECOND)
    store.certificate("cert_theirs", "shared")
    store.away.add("shared")
    await _removed(db)
    await _removed(db, SECOND)
    await _swept(db)
    for runner, organization in ((RUNNER, LOCAL), (OTHER_RUNNER, SECOND)):
        entries = await user_groups.list_ended_access(user(runner), db)
        assert [e.organization_id for e in entries if e.reason] == [organization]


@pytest.mark.parametrize("key,clusters", [("oak_two", ["lab", "synced"]), ("oak_theirs", ["lab"])])
async def test_a_secret_somebody_else_received_meanwhile_is_left_alone(store, role, audits, monkeypatch, key, clusters) -> None:
    db = await world()
    await _joined(db)
    store.key(key, *clusters)
    connections = ended_access._connections

    async def rotated_meanwhile(db: Any, key_ids: Any) -> Any:
        if key_ids == [key]:  # The last question before this one key is changed.
            store.rotated(key, by=RUNNER)
        return await connections(db, key_ids)

    monkeypatch.setattr(ended_access, "_connections", rotated_meanwhile)
    await _removed(db)
    await _swept(db)
    assert store.opens(key) == clusters
