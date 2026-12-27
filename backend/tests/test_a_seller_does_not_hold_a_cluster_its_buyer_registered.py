"""A seller keeps the cluster it sold, and gets nothing on one its buyer registered.

Provisioning creates a new buyer's organization with the seller's key minter as its creator, so every
rule that lets a creator run an organization lets the seller run the buyer's. That is right for the
cluster that was sold and wrong for a server the buyer registered into the same organization.
"""

from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core.whole_cluster_access import the_party_holds_it_whole
from app.models.db_models import (
    Organization,
    OrganizationCluster,
    OrganizationMember,
    TenantAccessPolicy,
    TenantPolicyAssignment,
    TenantPolicyRule,
)
from app.routers import integrations, organizations, tenant_access, user_groups
from app.services import cluster_parties
from app.services.cluster_access import holders
from app.services.snapshots.schedule_authority import _affiliated_organizations
from tests._cluster_access_world import LOCAL, LONER, RUNNER, SECOND, admin, user
from tests.test_a_new_cluster_belongs_where_its_registrant_chose import _holders, _reaches, _refused
from tests.test_a_new_cluster_belongs_where_its_registrant_chose import world as _world
from tests.test_a_server_is_registered_once import ELSEWHERE, audits, register, servers, vault  # noqa: F401

SELLER, BUYER, HELPER = RUNNER, LONER, "helper@example.com"
BUYERS, SOLD, OWN = 80, "lab", "buyers-own"
MOVED = "https://203.0.113.200:8443"


@pytest.fixture(autouse=True)
def fences(monkeypatch):
    @asynccontextmanager
    async def _open(*_a, **_k):
        yield

    monkeypatch.setattr(organizations, "_guard_organization_write", _open)
    monkeypatch.setattr(organizations, "_guard_cluster_write", _open)
    monkeypatch.setattr(organizations, "_binding_changed", lambda _cluster: None)


async def world(*, creator=SELLER, own=True, seller_row=None):
    """`lab`, which the seller registered, sold to a buyer who also registered `buyers-own`."""
    db = await _world()
    db.add(Organization(id=BUYERS, name="Buyer", slug="buyer", source="orcahub", external_id="ext-b",
                        api_key_id="oak_seller", created_by=creator))
    await db.commit()
    db.add_all([
        OrganizationMember(organization_id=BUYERS, user_email=BUYER, role="partner", invited_by="orcahub-sync"),
        OrganizationCluster(organization_id=BUYERS, cluster_id=SOLD, registered_by=None),
    ])
    if own:
        db.add(OrganizationCluster(organization_id=BUYERS, cluster_id=OWN, registered_by=BUYER))
    if seller_row:
        db.add(OrganizationMember(organization_id=BUYERS, user_email=SELLER, role=seller_row, invited_by=BUYER))
    await db.commit()
    return db


async def _whole(db, who, cluster):
    return await the_party_holds_it_whole(cluster, db, user(who))


async def _answers_for(db, who, cluster):
    return cluster in await holders.answerable(db, user(who), [cluster])


async def _members(db):
    rows = await db.execute(select(OrganizationMember.user_email).where(OrganizationMember.organization_id == BUYERS))
    return set(rows.scalars().all())


# ── what the seller keeps ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("own", [False, True], ids=["only-the-sale", "the-buyer-has-its-own-too"])
async def test_the_seller_keeps_the_cluster_it_sold(register, own) -> None:
    db = await world(own=own)
    assert await _reaches(db, SELLER, SOLD)
    assert await _whole(db, SELLER, SOLD)
    assert await _answers_for(db, SELLER, SOLD)
    assert not await cluster_parties.key_held_by_another_party(db, SELLER, "oak_seller", SOLD)
    assert await _affiliated_organizations(db, actor_email=SELLER, cluster_id=SOLD) == [LOCAL, BUYERS]
    await register(db, user(SELLER), SOLD, MOVED)
    assert sorted(await _holders(db, SOLD), key=str) == [(LOCAL, SELLER), (BUYERS, None)]


@pytest.mark.parametrize("own", [False, True], ids=["only-the-sale", "the-buyer-has-its-own-too"])
async def test_the_seller_still_binds_and_unbinds_its_own_clusters_there(own, monkeypatch) -> None:
    async def _bind(self, org_id, cluster_id, registered_by, granted_by=None):
        row = OrganizationCluster(organization_id=org_id, cluster_id=cluster_id, registered_by=registered_by)
        self.db.add(row)
        await self.db.commit()
        return row

    monkeypatch.setattr(organizations.OrganizationService, "bind_cluster", _bind)
    db = await world(own=own)
    db.add(OrganizationCluster(organization_id=LOCAL, cluster_id="second-lab", registered_by=SELLER))
    await db.commit()

    await organizations.bind_cluster(BUYERS, organizations.ClusterBindRequest(cluster_id="second-lab"), user(SELLER), db)
    assert await _whole(db, SELLER, "second-lab")
    for cluster in (SOLD, "second-lab"):
        await organizations.unbind_cluster(BUYERS, cluster, user(SELLER), db)
        assert [org for org, _who in await _holders(db, cluster)] == [LOCAL]


async def test_a_key_minter_with_no_row_of_their_own_still_reaches_what_was_sold() -> None:
    db = await world(creator="minter@example.test")
    assert await _reaches(db, "minter@example.test", SOLD)
    assert not await _reaches(db, "minter@example.test", OWN)


async def test_the_sellers_cluster_an_administrator_bound_there_stays_the_sellers() -> None:
    db = await world(own=False)
    db.add_all([
        OrganizationCluster(organization_id=LOCAL, cluster_id="lent", registered_by=HELPER),
        OrganizationCluster(organization_id=BUYERS, cluster_id="lent", granted_by="ops@example.test"),
        OrganizationCluster(organization_id=LOCAL, cluster_id="handed", registered_by=SELLER),
        OrganizationCluster(organization_id=BUYERS, cluster_id="handed", registered_by="ops@example.test"),
    ])
    await db.commit()
    for cluster in ("lent", "handed"):
        assert await _reaches(db, SELLER, cluster) and await _whole(db, SELLER, cluster), cluster
    await organizations.add_member(BUYERS, organizations.MemberAddRequest(user_email=HELPER), user(SELLER), db)
    assert HELPER in await _members(db), "the buyer has no cluster of its own"


async def test_a_buyer_with_no_cluster_of_its_own_is_looked_after_by_the_seller(monkeypatch) -> None:
    db = await world(own=False)
    await organizations.add_member(BUYERS, organizations.MemberAddRequest(user_email=HELPER), user(SELLER), db)
    listed = {entry.user_email for entry in await user_groups.list_user_groups(user(SELLER), db)}
    assert {BUYER, HELPER} <= listed


async def test_a_local_organization_is_run_by_whoever_created_it(register) -> None:
    """The creator of a local one chose to be, whoever registers into it."""
    db = await world()
    db.add(OrganizationCluster(organization_id=LOCAL, cluster_id="teammates", registered_by=HELPER))
    await db.execute(OrganizationMember.__table__.delete().where(
        OrganizationMember.organization_id == LOCAL, OrganizationMember.user_email == SELLER))
    await db.commit()
    assert await _reaches(db, SELLER, "teammates") and await _whole(db, SELLER, "teammates")
    assert await _answers_for(db, SELLER, "teammates")


# ── what the seller does not get ───────────────────────────────────────────────────────────────


async def test_the_seller_neither_sees_nor_holds_the_buyers_own_cluster() -> None:
    db = await world()
    assert not await _reaches(db, SELLER, OWN)
    assert not await _whole(db, SELLER, OWN)
    assert await cluster_parties.key_held_by_another_party(db, SELLER, "oak_seller", OWN)
    assert await _affiliated_organizations(db, actor_email=SELLER, cluster_id=OWN) == []
    assert await _reaches(db, BUYER, OWN) and await _whole(db, BUYER, OWN)


async def test_the_seller_cannot_register_the_buyers_own_cluster_again(register, vault) -> None:
    db = await world(own=False)
    await register(db, user(BUYER), OWN, ELSEWHERE, organization_id=BUYERS)
    before = {key: dict(value) for key, value in vault.records.items()}

    detail = await _refused(register(db, user(SELLER), OWN, MOVED), 403)

    assert detail["error"] == "cluster_owned_by_another"
    assert vault.records == before and await _holders(db, OWN) == [(BUYERS, BUYER)]
    await register(db, user(BUYER), OWN, MOVED)


async def test_the_seller_cannot_take_the_buyers_own_cluster_away() -> None:
    db = await world()
    await _refused(organizations.unbind_cluster(BUYERS, OWN, user(SELLER), db), 403)
    assert await _holders(db, OWN) == [(BUYERS, BUYER)]
    await organizations.unbind_cluster(BUYERS, OWN, user(BUYER), db)


async def test_the_seller_does_not_answer_for_the_buyers_own_cluster() -> None:
    db = await world()
    assert not await _answers_for(db, SELLER, OWN)
    assert await _answers_for(db, BUYER, OWN)


async def test_the_seller_cannot_let_people_into_an_organization_with_its_own_cluster() -> None:
    """Whoever joins that organization reaches its clusters, so its people are the buyer's to choose."""
    db = await world()
    await _refused(
        organizations.add_member(BUYERS, organizations.MemberAddRequest(user_email=SELLER), user(SELLER), db), 403)
    await _refused(organizations.remove_member(BUYERS, BUYER, user(SELLER), db), 403)
    await _refused(user_groups.assign_user_role(
        user_groups.AssignRoleRequest(user_email=HELPER, role="tenant", organization_id=BUYERS), user(SELLER), db), 403)
    await _refused(user_groups.remove_user_from_all(BUYER, user(SELLER), db), 404)
    assert await _members(db) == {BUYER}
    listed = {entry.user_email: entry for entry in await user_groups.list_user_groups(user(SELLER), db)}
    assert BUYER not in listed


async def test_the_seller_is_not_told_which_clusters_the_buyer_has() -> None:
    db = await world()
    shown = await organizations.list_cluster_bindings(BUYERS, user(SELLER), db)
    assert [row.cluster_id for row in shown] == [SOLD]
    for who in (user(BUYER), admin()):
        assert {row.cluster_id for row in await organizations.list_cluster_bindings(BUYERS, who, db)} == {SOLD, OWN}


async def _policy(db, name, cluster):
    policy = TenantAccessPolicy(organization_id=BUYERS, name=name, source="local", created_by=BUYER)
    db.add(policy)
    await db.commit()
    db.add(TenantPolicyRule(policy_id=policy.id, cluster_id=cluster, project_name="shop", instance_name="*",
                            permissions=["view"]))
    await db.commit()
    return policy.id


async def test_the_seller_manages_only_the_policies_on_what_it_sold(monkeypatch) -> None:
    @asynccontextmanager
    async def _open(*_a, **_k):
        yield

    monkeypatch.setattr(tenant_access, "_guard_rules_mutation", _open)
    monkeypatch.setattr(tenant_access, "_invalidate_acl_caches", lambda: None)
    db = await world()
    sold, own, everywhere = [await _policy(db, *each) for each in (("sold", SOLD), ("own", OWN), ("all", "*"))]
    policies = TenantAccessPolicy.__table__
    renamed = tenant_access.PolicyUpdate(name="renamed")

    for hidden in (own, everywhere):
        assignment = tenant_access.AssignmentCreate(policy_id=hidden, organization_id=BUYERS, user_email=BUYER)
        for call in (
            tenant_access.get_policy(hidden, user(SELLER), db),
            tenant_access.update_policy(hidden, renamed, user(SELLER), db),
            tenant_access.delete_policy(hidden, user(SELLER), db),
            tenant_access.create_assignment(assignment, user(SELLER), db),
        ):
            await _refused(call, 404)
    for organization in (None, BUYERS):
        shown = await tenant_access.list_policies(organization, user(SELLER), db)
        assert [policy.id for policy in shown.policies] == [sold]
        shown = await tenant_access.list_policies(organization, user(BUYER), db)
        assert {policy.id for policy in shown.policies} == {sold, own, everywhere}
    await tenant_access.delete_policy(sold, user(SELLER), db)
    assert set((await db.execute(select(policies.c.id))).scalars().all()) == {own, everywhere}


async def test_the_creator_is_recognized_whatever_the_case_of_the_address() -> None:
    db = await world(creator=SELLER.title())
    assert await cluster_parties.buyers_own_clusters(db, SELLER) == {BUYERS: {OWN}}


async def test_a_cluster_an_administrator_gave_the_buyer_is_the_buyers() -> None:
    db = await world(own=False)
    db.add(OrganizationCluster(organization_id=BUYERS, cluster_id=OWN, granted_by="ops@example.test"))
    await db.commit()
    assert not await _reaches(db, SELLER, OWN) and not await _whole(db, SELLER, OWN)
    assert await _reaches(db, BUYER, OWN)


# ── a row of the seller's own ──────────────────────────────────────────────────────────────────


async def test_a_seller_made_a_partner_there_runs_it(register) -> None:
    db = await world(seller_row="partner")
    assert await _reaches(db, SELLER, OWN) and await _whole(db, SELLER, OWN)
    assert await _answers_for(db, SELLER, OWN)
    await organizations.add_member(BUYERS, organizations.MemberAddRequest(user_email=HELPER), user(SELLER), db)
    await register(db, user(SELLER), OWN, MOVED)


async def test_a_seller_added_as_a_member_looks_but_does_not_decide(register) -> None:
    db = await world(seller_row="member")
    assert await _reaches(db, SELLER, OWN) and not await _whole(db, SELLER, OWN)
    with pytest.raises(HTTPException) as caught:
        await register(db, user(SELLER), OWN, MOVED)
    assert caught.value.status_code == 403
    await _refused(organizations.unbind_cluster(BUYERS, OWN, user(SELLER), db), 403)


async def test_a_buyer_of_two_sellers_is_no_different(register) -> None:
    db = await world()
    db.add(OrganizationCluster(organization_id=SECOND, cluster_id=OWN, registered_by=None))
    await db.commit()
    assert not await _reaches(db, SELLER, OWN) and not await _whole(db, SELLER, OWN)


async def test_the_seller_neither_reads_nor_revokes_who_uses_the_buyers_own_cluster(monkeypatch) -> None:
    @asynccontextmanager
    async def _open(*_a, **_k):
        yield

    monkeypatch.setattr(tenant_access, "_guard_rules_mutation", _open)
    monkeypatch.setattr(tenant_access, "_invalidate_acl_caches", lambda: None)
    db = await world()
    member = await db.scalar(select(OrganizationMember.id).where(OrganizationMember.organization_id == BUYERS))
    given = {}
    for name, cluster in (("sold", SOLD), ("own", OWN)):
        row = TenantPolicyAssignment(policy_id=await _policy(db, name, cluster), org_member_id=member, assigned_by=BUYER)
        db.add(row)
        await db.commit()
        given[name] = row.id

    async def _listed(who):
        shown = await tenant_access.list_assignments(BUYERS, None, user(who), db)
        return {row.id for row in getattr(shown, "assignments", shown)}

    assert await _listed(SELLER) == {given["sold"]}
    assert await _listed(BUYER) == set(given.values())
    await _refused(tenant_access.delete_assignment(given["own"], user(SELLER), db), 404)
    await tenant_access.delete_assignment(given["sold"], user(SELLER), db)
    assert await _listed(BUYER) == {given["own"]}


async def test_the_integrations_page_does_not_name_the_buyers_own_cluster(monkeypatch) -> None:
    async def _keys(ids):
        return {key: (None, None) for key in ids}

    async def _homes(*_a, **_k):
        return set()

    monkeypatch.setattr(integrations, "_owner_keys", _keys)
    monkeypatch.setattr(integrations, "keys_whose_home_the_user_partners", _homes)
    db = await world()

    async def _named(who):
        shown = await integrations.list_synced_organizations(None, who, db)
        rows = getattr(shown, "organizations", shown)
        return next(row.cluster_ids for row in rows if row.id == BUYERS)

    assert await _named(user(SELLER)) == [SOLD]
    assert await _named(user(BUYER)) == await _named(admin()) == sorted([SOLD, OWN])


async def test_the_seller_cannot_make_a_partner_of_the_buyers_organization() -> None:
    """Even on the cluster it sold: whoever joins there reaches what the buyer registered."""
    db = await world()
    row = (await db.execute(select(OrganizationCluster).where(
        OrganizationCluster.organization_id == BUYERS, OrganizationCluster.cluster_id == SOLD))).scalar_one()
    row.registered_by = SELLER
    await db.commit()
    held = [h for h in (await holders.answerable(db, user(SELLER), [SOLD]))[SOLD] if h.organization_id == BUYERS]
    assert len(held) == 1
    assert holders.full_access_blocked(held[0], await holders.runs(db, user(SELLER))) == "needs_partner"
    assert holders.full_access_blocked(held[0], await holders.runs(db, user(BUYER))) is None


async def test_the_key_that_made_the_sale_does_not_read_the_buyers_own_policies() -> None:
    db = await world()
    db.add_all([
        TenantAccessPolicy(id=501, organization_id=BUYERS, name="internal", created_by=BUYER, source="local"),
        TenantAccessPolicy(id=502, organization_id=BUYERS, name="both", created_by=BUYER, source="local"),
    ])
    await db.commit()
    db.add_all([
        TenantPolicyRule(policy_id=501, cluster_id=OWN, project_name="payroll", permissions=["view"]),
        TenantPolicyRule(policy_id=502, cluster_id=OWN, project_name="payroll", permissions=["view"]),
        TenantPolicyRule(policy_id=502, cluster_id=SOLD, project_name="bought", permissions=["view"]),
    ])
    await db.commit()
    from app.routers.integrations import get_policies_for_external

    async def rules(creator):
        answer = await get_policies_for_external(None, {"id": "oak_seller", "created_by": creator}, db)
        return {p["id"]: [r["cluster_id"] for r in p["rules"]] for p in answer["policies"] if p["id"] in (501, 502)}

    assert await rules(SELLER) == {502: [SOLD]}
    assert await rules(BUYER) == {501: [OWN], 502: [OWN, SOLD]}
