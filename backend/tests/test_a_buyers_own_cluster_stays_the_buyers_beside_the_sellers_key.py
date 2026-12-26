"""A buyer's own cluster stays the buyer's when the seller reaches it some other way.

The buyer's organization carries the seller's key, the buyer may add somebody from the seller's side to
look, and an Administrator may bind the cluster to the seller's organization too. None of those hands
over the cluster, its projects or its keys, and none of them costs the seller a cluster of its own.
"""

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import delete

from app.core import org_scope, sale_term
from app.models.cluster_access_models import ClusterViewer
from app.models.db_models import (
    Organization,
    OrganizationCluster,
    OrganizationMember,
    OrganizationOwnerKey,
    TenantAccessPolicy,
    TenantPolicyRule,
)
from app.models.tenant_rule_models import TenantRuleObservation
from app.routers import organizations, tenant_rule_orphans
from app.services import cluster_parties, lxd_key_bounds
from app.services.api_key_grant_bound import refuse_a_project_another_party_holds
from app.services.cluster_access import requests
from app.services.snapshots.schedule_authority import authorizing_organization_id
from tests._cluster_access_world import LOCAL, admin, user
from tests.test_a_new_cluster_belongs_where_its_registrant_chose import _holders, _reaches, _refused
from tests.test_a_seller_does_not_hold_a_cluster_its_buyer_registered import (  # noqa: F401
    BUYER, BUYERS, MOVED, OWN, SELLER, SOLD, _whole, fences, world,
)
from tests.test_a_server_is_registered_once import audits, register, servers, vault  # noqa: F401

MATE, HOME, SISTER = "mate@example.test", 70, 71
SECOND_LAB = "second-lab"  # the seller's own, bound to the buyer's organization as well


async def _with_a_home(db, *, looks=MATE):
    """The seller's organization OrcaHub synced: SELLER and MATE are partners, and it sold `lab2`."""
    db.add_all([
        Organization(id=HOME, name="Home", slug="home", source="orcahub", external_id="ext-h",
                     api_key_id="oak_seller", created_by="system"),
        Organization(id=SISTER, name="Sister", slug="sister", source="orcahub", external_id="ext-s",
                     api_key_id="oak_seller", created_by="system"),
    ])
    await db.commit()
    db.add_all([
        OrganizationMember(organization_id=HOME, user_email=MATE, role="partner"),
        OrganizationMember(organization_id=HOME, user_email=SELLER, role="partner"),
        OrganizationMember(organization_id=SISTER, user_email=MATE, role="member"),
        OrganizationMember(organization_id=BUYERS, user_email=looks, role="member", invited_by=BUYER),
        OrganizationCluster(organization_id=HOME, cluster_id="lab2", registered_by=SELLER),
        OrganizationCluster(organization_id=SISTER, cluster_id="sisters", registered_by=SELLER),
        OrganizationCluster(organization_id=HOME, cluster_id=SECOND_LAB, registered_by=MATE),
    ])
    await db.commit()
    db.add_all([
        OrganizationCluster(organization_id=BUYERS, cluster_id="lab2", registered_by=None),
        OrganizationCluster(organization_id=BUYERS, cluster_id=SECOND_LAB, registered_by=SELLER),
    ])
    await db.commit()
    return db


async def _second_lab(db):
    db.add_all([
        OrganizationCluster(organization_id=LOCAL, cluster_id=SECOND_LAB, registered_by=SELLER),
        OrganizationCluster(organization_id=BUYERS, cluster_id=SECOND_LAB, registered_by=SELLER),
    ])
    await db.commit()


async def _rule(db, organization, cluster, project):
    policy = TenantAccessPolicy(organization_id=organization, name=f"{cluster}-{project}", source="local", created_by="z")
    db.add(policy)
    await db.commit()
    rule = TenantPolicyRule(policy_id=policy.id, cluster_id=cluster, project_name=project, instance_name="*",
                            permissions=["view"])
    db.add(rule)
    await db.commit()
    return rule.id


# ── somebody from the seller's side, invited to look ───────────────────────────────────────────


@pytest.mark.parametrize("creator", [SELLER, "system"], ids=["provisioned", "synced"])
@pytest.mark.parametrize("who", [MATE, SELLER], ids=["a-teammate", "the-seller"])
async def test_somebody_the_buyer_let_in_to_look_does_not_hold_it(register, creator, who) -> None:
    db = await _with_a_home(await world(creator=creator), looks=who)
    assert "oak_seller" in await cluster_parties.side_keys(db, who), "the seller's key does reach this organization"
    assert await _reaches(db, who, OWN)
    assert not await _whole(db, who, OWN)
    await _refused(register(db, user(who), OWN, MOVED), 403)
    await _refused(organizations.unbind_cluster(BUYERS, OWN, user(who), db), 403)
    assert await _holders(db, OWN) == [(BUYERS, BUYER)]


async def test_the_sellers_side_keeps_every_cluster_it_registered_or_sold() -> None:
    db = await _with_a_home(await world())
    for who in (MATE, SELLER):
        for cluster in ("lab2", SECOND_LAB):
            assert await _whole(db, who, cluster), (who, cluster)
    assert await _whole(db, MATE, "sisters"), "a partner of the key's home registered it"


async def test_the_buyers_own_api_key_is_not_the_sellers_to_manage() -> None:
    db = await _with_a_home(await world())
    assert OWN in await cluster_parties.clusters_held_by_another_party(db, MATE, {OWN, "lab2"})
    assert await cluster_parties.key_held_by_another_party(db, SELLER, "oak_seller", OWN)
    assert not await cluster_parties.clusters_held_by_another_party(db, BUYER, {OWN})


# ── an Administrator bound it to the seller too ────────────────────────────────────────────────


async def test_an_administrators_binding_lets_the_seller_in_without_the_cluster(register) -> None:
    db = await world()
    db.add(OrganizationCluster(organization_id=LOCAL, cluster_id=OWN, granted_by="ops@example.test"))
    await db.commit()
    assert await _reaches(db, SELLER, OWN)
    assert not await _whole(db, SELLER, OWN)
    await _refused(register(db, user(SELLER), OWN, MOVED), 403)
    await _refused(organizations.unbind_cluster(BUYERS, OWN, user(SELLER), db), 403)
    shown = await organizations.list_cluster_bindings(BUYERS, user(SELLER), db)
    assert OWN in {row.cluster_id for row in shown}, "they may see it, so hiding it here would only confuse"


# ── projects ───────────────────────────────────────────────────────────────────────────────────


async def test_the_buyers_projects_on_its_own_cluster_are_not_the_sellers() -> None:
    db = await world()
    await _rule(db, BUYERS, OWN, "buyer-shop")
    await _rule(db, BUYERS, SOLD, "sold-shop")
    assert await org_scope.partner_projects_on(db, SELLER, {OWN, SOLD}) == {
        OWN: {"default"}, SOLD: {"default", "sold-shop"}}
    assert "buyer-shop" in (await org_scope.partner_projects_on(db, BUYER, {OWN}))[OWN]
    assert await org_scope.org_to_hold_project_grant(SELLER, OWN, db) is None
    assert await org_scope.org_to_hold_project_grant(SELLER, SOLD, db) is not None
    assert await lxd_key_bounds._projects_own_policies_name(db, SELLER, OWN) == set()
    assert await lxd_key_bounds._projects_own_policies_name(db, SELLER, SOLD) == {"sold-shop"}
    foreign = {"id": "oak_other", "created_by": SELLER}
    with pytest.raises(HTTPException):
        await refuse_a_project_another_party_holds(db, foreign, OWN, "buyer-shop")
    await refuse_a_project_another_party_holds(db, foreign, SOLD, "sold-shop")


async def test_a_reported_rule_on_the_buyers_own_cluster_is_not_shown_to_the_seller() -> None:
    db = await world()
    TenantRuleObservation.__table__.create(db.sync.connection())
    now = datetime.now(timezone.utc)
    for cluster in (OWN, SOLD):
        db.add(TenantRuleObservation(rule_id=await _rule(db, BUYERS, cluster, "gone"), cluster_id=cluster,
                                     project_name="gone", instance_name="*", first_missing_at=now,
                                     last_missing_at=now, reported_at=now))
    await db.commit()
    for who, expected in ((user(SELLER), {SOLD}), (user(BUYER), {SOLD, OWN}), (admin(), {SOLD, OWN})):
        listed = await tenant_rule_orphans.list_orphan_rules(who, db)
        assert {rule.cluster_id for rule in listed.rules} == expected and listed.total == len(expected)


async def test_what_the_buyer_sells_back_is_a_purchase_for_the_seller() -> None:
    db = await world()
    db.add(Organization(id=90, name="Bought", slug="bought", source="orcahub", external_id="ext-x",
                        api_key_id="oak_buyer", created_by=BUYER))
    await db.commit()
    db.add_all([
        OrganizationMember(organization_id=90, user_email=SELLER, role="partner"),
        OrganizationCluster(organization_id=90, cluster_id=OWN, registered_by=None),
    ])
    await db.commit()
    assert await sale_term.reaches_only_by_purchase(db, SELLER, OWN)
    assert await sale_term.sold_to_without_registering(db, 90, {OWN}, SELLER) == {OWN}
    assert await sale_term.sold_to_without_registering(db, 90, {OWN}, BUYER) == set()
    for sold in (SOLD,):
        assert not await sale_term.reaches_only_by_purchase(db, SELLER, sold)
        assert await sale_term.sold_to_without_registering(db, BUYERS, {sold}, SELLER) == set()


# ── what this must not cost the seller ─────────────────────────────────────────────────────────


async def test_the_sellers_schedule_keeps_running_on_its_own_cluster_bound_there() -> None:
    db = await world()
    await _second_lab(db)
    await _rule(db, BUYERS, SECOND_LAB, "shop")
    await _rule(db, BUYERS, OWN, "shop")

    async def authority(cluster):
        return await authorizing_organization_id(db, actor_email=SELLER, cluster_id=cluster, project="shop")

    assert await authority(SECOND_LAB) == BUYERS
    assert await authority(OWN) is None


async def test_the_seller_is_offered_its_own_clusters_to_bind_and_told_who_bound_them() -> None:
    db = await world()
    db.add(OrganizationCluster(organization_id=LOCAL, cluster_id="third-lab", registered_by=SELLER))
    await _second_lab(db)
    assert await organizations.list_cluster_bind_candidates(BUYERS, user(SELLER), db) == ["third-lab"]
    shown = {row.cluster_id: row.registered_by for row in await organizations.list_cluster_bindings(BUYERS, user(SELLER), db)}
    assert shown == {SOLD: None, SECOND_LAB: SELLER}


async def test_the_seller_takes_back_a_view_only_grant_on_its_own_cluster_alone() -> None:
    db = await world()
    await _second_lab(db)
    for cluster, may in ((SECOND_LAB, True), (OWN, False)):
        viewer = ClusterViewer(cluster_id=cluster, registration_id=f"reg-{cluster}", user_email="v@example.test",
                               organization_id=BUYERS, granted_by="z", created_at=datetime.now(timezone.utc))
        assert await requests.may_manage_viewer(db, user(SELLER), viewer) is may


async def test_the_seller_still_renames_the_organization_it_created(monkeypatch) -> None:
    db = await world()
    renamed = []

    async def update(_self, org_id, **changes):
        renamed.append((org_id, changes["name"]))

    monkeypatch.setattr(organizations.OrganizationService, "update_organization", update)
    await _refused(organizations.update_organization(
        BUYERS, organizations.OrgUpdateRequest(name="Buyer Ltd"), user(SELLER), db), 404)
    assert renamed == [(BUYERS, "Buyer Ltd")]


async def test_a_partner_row_counts_whatever_its_case() -> None:
    db = await world()
    db.add(OrganizationMember(organization_id=BUYERS, user_email=SELLER.title(), role="partner"))
    await db.commit()
    assert await cluster_parties.buyers_own_clusters(db, SELLER) == {}


# ── a key's minter who is no partner of the key's home ─────────────────────────────────────────

MINTER = "minter@example.test"


async def _minted_by_somebody_else(db, *, row):
    """MATE registered the seller's cluster in the home; MINTER only made the key and sold with it."""
    await _with_a_home(db)
    db.add(Organization(id=95, name="Later buyer", slug="later-buyer", source="orcahub", external_id="ext-l",
                        api_key_id="oak_seller", created_by=MINTER))
    await db.commit()
    db.add(OrganizationCluster(organization_id=95, cluster_id="buyers-second", registered_by=BUYER))
    if row:
        db.add(OrganizationMember(organization_id=HOME, user_email=MINTER, role=row))
    await db.commit()
    return db


@pytest.mark.parametrize("sold_before", [False, True], ids=["first-sale", "later-sale"])
@pytest.mark.parametrize("row", [None, "member", "partner"])
async def test_a_minter_outside_the_home_keeps_selling_the_homes_cluster(row, sold_before) -> None:
    db = await _minted_by_somebody_else(await world(), row=row)
    cluster = "home-stock"
    db.add(OrganizationCluster(organization_id=HOME, cluster_id=cluster, registered_by=MATE))
    if sold_before:
        db.add(OrganizationCluster(organization_id=95, cluster_id=cluster, registered_by=None))
    await db.commit()
    assert "oak_seller" in await cluster_parties.side_keys(db, MINTER)
    assert await cluster_parties.clusters_held_by_another_party(db, MINTER, {cluster}) == set()
    assert await cluster_parties.clusters_held_by_another_party(db, MINTER, {"buyers-second"}) == {"buyers-second"}


async def test_an_administrators_grant_to_both_sides_reads_the_same_for_every_seller() -> None:
    db = await _with_a_home(await world())
    for organization in (HOME, BUYERS):
        db.add(OrganizationCluster(organization_id=organization, cluster_id="plat", granted_by="ops@example.test"))
    await db.commit()
    for who in (MATE, SELLER):
        assert await cluster_parties.clusters_held_by_another_party(db, who, {"plat"}) == set(), who


@pytest.mark.parametrize("who", [MATE, SELLER], ids=["a-teammate", "the-seller"])
async def test_a_buyer_whose_sale_ended_is_still_a_buyer(who) -> None:
    db = await _with_a_home(await world(creator="system"), looks=who)
    await db.execute(delete(OrganizationCluster).where(
        OrganizationCluster.organization_id == BUYERS, OrganizationCluster.cluster_id != OWN))
    await db.commit()
    # Another buyer keeps proving the seller's home.
    db.add(Organization(id=95, name="Later buyer", slug="later-buyer", source="orcahub", external_id="ext-l",
                        api_key_id="oak_seller", created_by="system"))
    await db.commit()
    db.add(OrganizationCluster(organization_id=95, cluster_id="lab2", registered_by=None))
    await db.commit()
    assert not await _whole(db, who, OWN)
    assert await _whole(db, who, "lab2")


async def test_the_very_first_sale_works_before_any_sale_proves_the_home() -> None:
    db = await world()
    db.add_all([
        Organization(id=HOME, name="Home", slug="home", source="orcahub", external_id="ext-h",
                     api_key_id="oak_seller", created_by="system"),
        Organization(id=95, name="Later buyer", slug="later-buyer", source="orcahub", external_id="ext-l",
                     api_key_id="oak_seller", created_by=MINTER),
    ])
    await db.commit()
    db.add_all([
        OrganizationMember(organization_id=HOME, user_email=MATE, role="partner"),
        OrganizationCluster(organization_id=HOME, cluster_id="home-stock", registered_by=MATE),
    ])
    await db.commit()
    assert await cluster_parties.home_partner_keys(db, MATE) == set(), "no sale proves the home yet"
    assert await cluster_parties.clusters_held_by_another_party(db, MINTER, {"home-stock"}) == set()


@pytest.mark.parametrize("co_owned", [False, True], ids=["one-key", "another-seller-owns-it-too"])
async def test_a_buyer_is_not_the_home_when_the_sellers_is_gone(co_owned) -> None:
    """The oldest synced organization on the key is then a buyer's, and the sale to it says so."""
    db = await world(creator="system")
    if co_owned:
        db.add(OrganizationOwnerKey(organization_id=BUYERS, api_key_id="oak_other", added_via="claim"))
    # Selling to somebody else keeps the key on the seller's side.
    db.add(Organization(id=95, name="Later buyer", slug="later-buyer", source="orcahub", external_id="ext-l",
                        api_key_id="oak_seller", created_by=SELLER))
    await db.commit()
    db.add(OrganizationMember(organization_id=BUYERS, user_email=SELLER, role="member", invited_by=BUYER))
    await db.commit()
    assert "oak_seller" in await cluster_parties.side_keys(db, SELLER)
    assert await _reaches(db, SELLER, OWN)
    assert not await _whole(db, SELLER, OWN)
    assert await _whole(db, SELLER, SOLD)


@pytest.mark.parametrize("home_key", [None, "oak_reconnected"], ids=["home-deleted", "home-on-another-key"])
async def test_a_seller_without_its_home_on_the_key_cannot_let_itself_in(home_key) -> None:
    """The buyer's founder has two organizations on the key. Taking the older one for the seller's home
    would make the founder the seller's colleague, and the cluster in the newer one the seller's."""
    db = await world(own=False, creator="system")
    if home_key:
        db.add(Organization(id=HOME, name="Home", slug="home", source="orcahub", external_id="ext-h",
                            api_key_id=home_key, created_by="system"))
    db.add(Organization(id=95, name="Second", slug="second", source="orcahub", external_id="ext-l",
                        api_key_id="oak_seller", created_by=MINTER))
    await db.commit()
    if home_key:
        db.add(OrganizationCluster(organization_id=HOME, cluster_id="home-stock", registered_by=MATE))
    db.add_all([
        OrganizationMember(organization_id=95, user_email=BUYER, role="partner"),
        OrganizationCluster(organization_id=BUYERS, cluster_id="home-stock", registered_by=None),
        OrganizationCluster(organization_id=95, cluster_id="home-stock", registered_by=None),
        OrganizationCluster(organization_id=95, cluster_id=OWN, registered_by=BUYER),
        OrganizationCluster(organization_id=BUYERS, cluster_id="buyers-first", registered_by=BUYER),
    ])
    await db.commit()
    assert "oak_seller" in await cluster_parties.side_keys(db, MINTER)
    assert 95 not in await cluster_parties.run_rosters(db, MINTER), "adding themselves would let them in"
    db.add(OrganizationMember(organization_id=95, user_email=MINTER, role="member", invited_by=BUYER))
    db.add(OrganizationMember(organization_id=BUYERS, user_email=MINTER, role="member", invited_by=BUYER))
    await db.commit()
    held = await cluster_parties.clusters_held_by_another_party(db, MINTER, {OWN, "buyers-first"})
    assert held == {OWN, "buyers-first"}
