"""A purchase that ended no longer makes its organization a holder of the cluster.

OrcaHub revokes the buyer's access when a sale ends and the binding stays as the record of it. The
party rules counted that binding for ever, so the owner's keys stayed narrowed and later paid
orders on the cluster were refused. A sale that runs, or is in retention, counts as before; so does
a binding somebody registered or an Administrator granted. An account that is on the cluster only
by its own purchase gains nothing when another buyer's sale ends.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from sqlalchemy import delete, select

from app.core import sale_term
from app.models.db_models import (
    Organization,
    OrganizationCluster,
    OrganizationMember,
    TenantAccessPolicy,
    TenantPolicyRule,
)
from app.services import cluster_parties, orcahub_reach
from tests._running_purchases import party_session

OWNER, BUYER, FOUNDER = "owner@example.test", "buyer@example.test", "founder@example.test"
HOME, SOLD, RIVAL, SECOND = 1, 2, 3, 4
CLUSTER = "mini-1"
NOW = datetime.now(timezone.utc)
RUNNING = (None, None)
RETENTION = (NOW - timedelta(days=1), NOW + timedelta(days=5))
OVER = (NOW - timedelta(days=9), NOW - timedelta(days=1))


def _org(org_id: int, key: str, *, source: str = "orcahub", active: bool = True) -> Organization:
    return Organization(id=org_id, name=f"org-{org_id}", slug=f"org-{org_id}", created_by="system",
                        is_active=active, source=source, api_key_id=key)


async def _buy(db: Any, org_id: int, term: tuple = RUNNING, *, source: str = "orcahub", cluster: str = CLUSTER) -> None:
    policy = TenantAccessPolicy(organization_id=org_id, name=f"auto:shop-{org_id}-{source}-{cluster}", source=source,
                                created_by="orcahub-provisioning", term_ended_at=term[0], access_ends_at=term[1])
    db.add(policy)
    await db.commit()
    db.add(TenantPolicyRule(policy_id=policy.id, cluster_id=cluster, project_name=f"shop-{org_id}", permissions=["view"]))
    await db.commit()


async def _world(term: Optional[tuple], *, stamp: Optional[dict] = None, source: str = "orcahub", active: bool = True) -> Any:
    """The owner's home registered the cluster; an organization on another key bought on it."""
    db = party_session()
    db.add_all([_org(HOME, "oak_owner"), _org(SOLD, "oak_gone", source=source, active=active),
                OrganizationMember(organization_id=HOME, user_email=OWNER, role="partner"),
                OrganizationMember(organization_id=SOLD, user_email=FOUNDER, role="partner")])
    await db.commit()
    db.add_all([OrganizationCluster(organization_id=HOME, cluster_id=CLUSTER, registered_by=OWNER),
                OrganizationCluster(organization_id=SOLD, cluster_id=CLUSTER, **(stamp or {}))])
    await db.commit()
    if term is not None:
        await _buy(db, SOLD, term)
    return db


async def _held(db: Any, email: str = OWNER) -> bool:
    return CLUSTER in await cluster_parties.clusters_held_by_another_party(db, email, {CLUSTER})


@pytest.mark.parametrize("term", [RUNNING, RETENTION], ids=["running", "retention"])
async def test_a_sale_that_gives_access_still_holds_the_cluster(term: tuple) -> None:
    db = await _world(term)
    assert await _held(db)
    assert await sale_term.ended_purchases(db, {CLUSTER}) == set()
    assert await cluster_parties.key_held_by_another_party(db, OWNER, "oak_owner", CLUSTER)


@pytest.mark.parametrize("term", [None, OVER], ids=["revoked", "past-retention"])
async def test_a_sale_that_ended_does_not(term: Optional[tuple]) -> None:
    db = await _world(term)
    assert not await _held(db)
    assert await sale_term.ended_purchases(db, {CLUSTER}) == {(SOLD, CLUSTER)}
    assert not await cluster_parties.key_held_by_another_party(db, OWNER, "oak_owner", CLUSTER)
    assert await cluster_parties.default_view_only_clusters(db, OWNER, {CLUSTER}) == set()


async def test_buying_again_counts_at_once() -> None:
    db = await _world(None)
    assert not await _held(db)
    await _buy(db, SOLD)
    assert await _held(db)


async def test_an_inactive_organizations_running_sale_still_counts() -> None:
    assert await _held(await _world(RUNNING, active=False))


@pytest.mark.parametrize("stamp", [{"registered_by": BUYER}, {"granted_by": "ops@example.test"}], ids=["registered", "granted"])
async def test_a_binding_somebody_made_never_ends_with_a_sale(stamp: dict) -> None:
    db = await _world(None, stamp=stamp)
    assert await _held(db)
    assert await sale_term.ended_purchases(db, {CLUSTER}) == set()


async def test_a_local_organization_never_ends_with_a_sale() -> None:
    assert await _held(await _world(None, source="local"))


async def test_a_rule_the_founder_wrote_does_not_keep_the_sale_alive() -> None:
    db = await _world(None)
    await _buy(db, SOLD, source="local")
    assert not await _held(db)


async def test_a_purchase_on_another_cluster_does_not_count_here() -> None:
    db = await _world(None)
    await _buy(db, SOLD, cluster="mini-2")
    assert not await _held(db)


async def test_with_terms_not_enforced_a_past_date_ends_nothing(monkeypatch) -> None:
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(tenant_term_enforcement_enabled=False))
    assert await _held(await _world(OVER))
    assert not await _held(await _world(None)), "a revoked purchase has no rule left, whatever the setting"


async def test_one_ended_sale_does_not_hide_another_partner() -> None:
    db = await _world(None)
    db.add(_org(RIVAL, "oak_rival"))
    await db.commit()
    db.add(OrganizationCluster(organization_id=RIVAL, cluster_id=CLUSTER, granted_by="ops@example.test"))
    await db.commit()
    assert await _held(db)


async def test_another_buyers_end_widens_no_buyers_reach() -> None:
    """Nobody is recorded as the cluster's owner, and two organizations bought on it. When one sale
    ends the other buyer must not be taken for the party that holds the cluster whole."""
    db = party_session()
    db.add_all([_org(SOLD, "oak_gone"), _org(SECOND, "oak_second"),
                OrganizationMember(organization_id=SECOND, user_email=BUYER, role="partner")])
    await db.commit()
    db.add_all([OrganizationCluster(organization_id=o, cluster_id=CLUSTER) for o in (SOLD, SECOND)])
    await db.commit()
    await _buy(db, SECOND)
    assert await sale_term.ended_purchases(db, {CLUSTER}) == {(SOLD, CLUSTER)}
    assert await _held(db, BUYER)
    assert await cluster_parties.default_view_only_clusters(db, BUYER, {CLUSTER}) == {CLUSTER}


async def test_the_former_buyer_itself_still_reads_the_cluster_as_the_owners() -> None:
    assert await _held(await _world(None), FOUNDER)


async def test_no_ended_sale_asks_nothing_more_of_the_database() -> None:
    db = await _world(RUNNING, stamp={"granted_by": "ops@example.test"})
    db.statements.clear()
    await _held(db)
    assert not [s for s in db.statements if "tenant_policy_rules" in str(s)]


# ── project events for OrcaHub ─────────────────────────────────────────────────────────────────

async def _hears(db: Any, project: str = "owners-app") -> set:
    orgs = (await db.execute(select(Organization).order_by(Organization.id))).scalars().all()
    return {org.id for org in await orcahub_reach.organizations_reaching(db, CLUSTER, project, orgs)}


async def test_the_owner_hears_its_own_projects_again_once_the_sale_ended() -> None:
    assert await _hears(await _world(RUNNING)) == set(), "a running sale: only projects a party's policies name"
    assert await _hears(await _world(None)) == {HOME}


async def test_a_former_buyer_never_hears_the_owners_projects() -> None:
    db = await _world(None)
    await db.execute(delete(OrganizationCluster).where(OrganizationCluster.organization_id == HOME))
    await db.commit()
    db.add(OrganizationCluster(organization_id=HOME, cluster_id=CLUSTER, granted_by="ops@example.test"))
    await db.commit()
    assert SOLD not in await _hears(db)


async def test_two_buyers_do_not_hear_each_other_after_one_ends() -> None:
    db = party_session()
    db.add_all([_org(SOLD, "oak_gone"), _org(SECOND, "oak_second")])
    await db.commit()
    db.add_all([OrganizationCluster(organization_id=o, cluster_id=CLUSTER) for o in (SOLD, SECOND)])
    await db.commit()
    await _buy(db, SECOND)
    assert await _hears(db, "shop-2") == set(), "the former buyer's leftover project is nobody's"
    assert await _hears(db, "shop-4") == {SECOND}


# ── what the organization list says about a purchase ───────────────────────────────────────────

@pytest.mark.parametrize("term,phase", [(RUNNING, "active"), (RETENTION, "read_only"), (OVER, "ended"), (None, "ended")])
async def test_a_purchase_says_where_it_stands(term: Optional[tuple], phase: str) -> None:
    db = await _world(term)
    pair = (SOLD, CLUSTER)
    said, ends = (await sale_term.purchase_states(db, [pair]))[pair]
    assert said == phase
    assert (ends is not None) is bool(term and term[1])


async def test_a_past_date_is_running_while_terms_are_not_enforced(monkeypatch) -> None:
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(tenant_term_enforcement_enabled=False))
    db = await _world(OVER)
    assert (await sale_term.purchase_states(db, [(SOLD, CLUSTER)]))[(SOLD, CLUSTER)][0] == "active"
