"""Where a newly registered cluster belongs.

Any Partner can add any address to their organization, as a member from the page or as a partner
through an API key, an Administrator can make anybody a partner of one, and OrcaHub makes every buyer
a tenant of the seller. None of it asks that person, so none of those rows may decide who receives
their next cluster. It goes by itself only to an organization they created; otherwise it stays theirs,
or they have to say.
"""

from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException, Response
from pydantic import ValidationError
from sqlalchemy import select

from app.core import org_scope
from app.core.whole_cluster_access import the_party_holds_it_whole
from app.models.db_models import Organization, OrganizationCluster, OrganizationMember
from app.models.schemas import ClusterRegisterRequest
from app.routers import cluster_registration, organizations
from app.routers.integrations import SYNC_INVITER
from app.services import registration_organization
from tests._cluster_access_world import world as _shared_world
from tests._cluster_access_world import (
    LOCAL, LONER, MEMBER, OTHER_RUNNER, RUNNER, SECOND, STRANGER, SYNCED, SYNCED_RUNNER, TENANT, admin, user,
)
from tests.test_a_server_is_registered_once import ELSEWHERE, audits, register, servers, vault  # noqa: F401

NEW = "andis-own"
PUSHED = 70


async def world():
    """The shared one, with RUNNER as the person who created Lab Team."""
    db = await _shared_world()
    (await db.get(Organization, LOCAL)).created_by = RUNNER
    await db.commit()
    return db


async def _pushed(email, *, base=None):
    """`email` as a partner of an organization RUNNER's API key synced, which any Partner can do."""
    db = base or await world()
    db.add(Organization(id=PUSHED, name="Pushed Inc", slug="pushed-inc", source="orcahub", external_id="ext-p",
                        api_key_id="oak_push", created_by="system"))
    await db.commit()
    db.add_all([
        OrganizationMember(organization_id=PUSHED, user_email=RUNNER, role="partner", invited_by=SYNC_INVITER),
        OrganizationMember(organization_id=PUSHED, user_email=email, role="partner", invited_by=SYNC_INVITER),
    ])
    await db.commit()
    return db


async def _holders(db, cluster=NEW):
    rows = await db.execute(
        select(OrganizationCluster.organization_id, OrganizationCluster.registered_by)
        .where(OrganizationCluster.cluster_id == cluster)
    )
    return [tuple(row) for row in rows.all()]


async def _reaches(db, who, cluster=NEW):
    return cluster in await org_scope.get_user_allowed_clusters(user(who), db)


async def _join(db, organization, email, role="member"):
    db.add(OrganizationMember(organization_id=organization, user_email=email, role=role))
    await db.commit()


async def _refused(call, status):
    with pytest.raises(HTTPException) as caught:
        await call
    assert caught.value.status_code == status, caught.value.detail
    return caught.value.detail


async def _places(db, who):
    return await cluster_registration.registration_organizations(Response(), user(who), db)


def _listed(answer):
    return [(place.organization_id, place.name) for place in answer.options]


# ── nobody receives a cluster unseen ─────────────────────────────────────────────────────────────


async def test_whoever_adds_somebody_does_not_receive_their_next_cluster(register, monkeypatch) -> None:
    @asynccontextmanager
    async def _open(*_a, **_k):
        yield

    monkeypatch.setattr(organizations, "_guard_organization_write", _open)
    db = await world()
    await organizations.add_member(LOCAL, organizations.MemberAddRequest(user_email=STRANGER), user(RUNNER), db)

    answer = await register(db, user(STRANGER), NEW, ELSEWHERE)

    assert await _holders(db) == [(None, STRANGER)]
    assert await _reaches(db, STRANGER)
    assert not await _reaches(db, RUNNER)
    assert not await the_party_holds_it_whole(NEW, db, user(RUNNER))
    assert (answer.organization_id, answer.organization_name, answer.own_name) == (None, None, True)
    assert "under your name" in answer.message


@pytest.mark.parametrize("who", [TENANT, STRANGER], ids=["bought-from-them", "in-no-organization"])
async def test_a_purchase_or_no_organization_leaves_it_under_their_own_name(register, who) -> None:
    db = await world()
    await register(db, user(who), NEW, ELSEWHERE)
    assert await _holders(db) == [(None, who)]
    assert not await _reaches(db, RUNNER)
    assert _listed(await _places(db, who)) == [(None, None)]


async def test_only_someone_in_no_organization_is_told_to_connect_orcahub(register) -> None:
    db = await world()
    nobody = await register(db, user(STRANGER), NEW, ELSEWHERE)
    assert "OrcaHub" in nobody.message
    db = await world()
    buyer = await register(db, user(TENANT), "buyers-own", ELSEWHERE.replace("99", "98"))
    assert "OrcaHub" not in buyer.message and "under your name" in buyer.message


# ── the choice ───────────────────────────────────────────────────────────────────────────────────


async def test_a_member_is_asked_and_may_pick_that_organization(register, audits) -> None:
    db = await world()
    await _join(db, SECOND, MEMBER)
    offered = await _places(db, MEMBER)
    assert offered.default.organization_id is None
    assert _listed(offered) == [(None, None), (LOCAL, "Lab Team"), (SECOND, "Second Team")]

    answer = await register(db, user(MEMBER), NEW, ELSEWHERE, organization_id=SECOND)

    assert await _holders(db) == [(SECOND, MEMBER)]
    assert (answer.organization_id, answer.organization_name) == (SECOND, "Second Team")
    assert await _reaches(db, OTHER_RUNNER) and not await _reaches(db, RUNNER)
    assert audits[-1]["target_organization_id"] == SECOND
    assert "organization_id" not in audits[-1]["details"], "the details reach other parties on the cluster"


async def test_an_organization_they_created_receives_it_as_before(register) -> None:
    db = await world()
    await _join(db, SECOND, RUNNER)
    offered = await _places(db, RUNNER)
    assert _listed(offered) == [(LOCAL, "Lab Team")], "one place, so nothing is asked"
    assert offered.default == offered.options[0]
    answer = await register(db, user(RUNNER), NEW, ELSEWHERE)
    assert await _holders(db) == [(LOCAL, RUNNER)] and answer.organization_id == LOCAL


async def test_someone_who_runs_several_keeps_the_first_and_may_pick_another(register) -> None:
    db = await _with_an_own_organization(RUNNER)
    offered = await _places(db, RUNNER)
    assert offered.default.organization_id == LOCAL
    assert _listed(offered) == [(LOCAL, "Lab Team"), (90, "Own")]
    await register(db, user(RUNNER), NEW, ELSEWHERE, organization_id=90)
    assert await _holders(db) == [(90, RUNNER)]


@pytest.mark.parametrize("who, asked", [
    (TENANT, LOCAL), (MEMBER, SECOND), (STRANGER, LOCAL), (RUNNER, SECOND), (MEMBER, 4040),
], ids=["a-purchase", "somebody-elses", "no-row", "a-runner-elsewhere", "does-not-exist"])
async def test_an_organization_they_may_not_use_is_refused_before_anything_is_written(
    register, vault, audits, who, asked
) -> None:
    db = await world()
    before = {path: dict(record) for path, record in vault.records.items()}
    detail = await _refused(register(db, user(who), NEW, ELSEWHERE, organization_id=asked), 403)
    assert detail == await _refused(register(db, user(who), NEW, ELSEWHERE, organization_id=9999), 403), (
        "the answer does not say whether the organization exists"
    )
    assert vault.records == before and audits == [] and await _holders(db) == []


async def test_an_inactive_organization_is_no_place(register) -> None:
    db = await world()
    (await db.get(Organization, LOCAL)).is_active = False
    await db.commit()
    assert _listed(await _places(db, MEMBER)) == [(None, None)]
    await _refused(register(db, user(MEMBER), NEW, ELSEWHERE, organization_id=LOCAL), 403)


async def test_the_choices_are_never_cached() -> None:
    response = Response()
    await cluster_registration.registration_organizations(response, user(MEMBER), await world())
    assert response.headers["Cache-Control"] == "no-store"


# ── registering it again ─────────────────────────────────────────────────────────────────────────


async def _with_an_own_organization(who):
    db = await world()
    db.add(Organization(id=90, name="Own", slug="own", source="local", created_by=who))
    await db.commit()
    return db


async def test_registering_it_again_keeps_it_under_their_own_name(register) -> None:
    db = await world()
    await register(db, user(MEMBER), NEW, ELSEWHERE)
    again = await register(db, user(MEMBER), NEW, ELSEWHERE)
    assert await _holders(db) == [(None, MEMBER)], "no second row"
    assert again.own_name and again.organization_id is None


@pytest.mark.parametrize("who, first, then, named", [
    (MEMBER, None, LOCAL, "belongs to you"), (RUNNER, LOCAL, 90, "belongs to Lab Team"),
])
async def test_another_choice_for_a_registered_cluster_is_refused_and_moves_nothing(
    register, vault, who, first, then, named
) -> None:
    db = await (_with_an_own_organization(who) if who == RUNNER else world())
    await register(db, user(who), NEW, ELSEWHERE, organization_id=first)
    before = {path: dict(record) for path, record in vault.records.items()}
    assert named in await _refused(register(db, user(who), NEW, ELSEWHERE, organization_id=then), 409)
    assert await _holders(db) == [(first, who)] and vault.records == before


async def test_a_member_who_gave_it_to_an_organization_no_longer_decides_about_it(register, vault) -> None:
    """The page says so before they pick: only the people who run it hold the cluster from then on."""
    db = await world()
    await register(db, user(MEMBER), NEW, ELSEWHERE, organization_id=LOCAL)
    before = {path: dict(record) for path, record in vault.records.items()}
    for asked in (None, LOCAL):
        await _refused(register(db, user(MEMBER), NEW, ELSEWHERE, organization_id=asked), 403)
    assert await _holders(db) == [(LOCAL, MEMBER)] and vault.records == before


async def test_an_own_name_cluster_registered_again_joins_the_organization_they_run_by_now(register, shares) -> None:
    db = await world()
    await register(db, user(STRANGER), NEW, ELSEWHERE)
    db.add(Organization(id=90, name="Own", slug="own", source="local", created_by=STRANGER))
    await db.commit()
    again = await register(db, user(STRANGER), NEW, ELSEWHERE)
    assert await _holders(db) == [(90, STRANGER)] and again.organization_id == 90
    assert await the_party_holds_it_whole(NEW, db, user(STRANGER)), "no row of their own name stays beside it"


async def test_the_organization_picked_first_is_kept_when_nothing_is_sent_the_second_time(register) -> None:
    db = await _with_an_own_organization(RUNNER)
    await register(db, user(RUNNER), NEW, ELSEWHERE, organization_id=90)
    again = await register(db, user(RUNNER), NEW, ELSEWHERE)
    assert await _holders(db) == [(90, RUNNER)] and again.organization_id == 90


@pytest.mark.parametrize("role", [None, "tenant", "member"])
@pytest.mark.parametrize("owner, home, name", [(STRANGER, None, None), (RUNNER, LOCAL, "Lab Team")])
@pytest.mark.parametrize("fields", [{}, {"own_name": True}, {"organization_id": 90}], ids=str)
async def test_an_admin_who_registers_somebodys_cluster_again_takes_no_row(
    register, role, owner, home, name, fields
) -> None:
    """The page sends the place it shows, so an admin's own is no request to take the cluster."""
    db = await (_with_an_own_organization(admin().email) if "organization_id" in fields else world())
    await register(db, user(owner), NEW, ELSEWHERE)
    if role:
        await _join(db, SECOND, admin().email, role)
    answer = await register(db, admin(), NEW, ELSEWHERE, **fields)
    assert await _holders(db) == [(home, owner)]
    assert (answer.organization_id, answer.organization_name, answer.own_name) == (home, name, False)
    assert "under your name" not in answer.message, "it is somebody else's"


async def test_a_sale_is_not_named_as_who_the_cluster_belongs_to(register, monkeypatch) -> None:
    db = await _with_an_own_organization(RUNNER)
    await register(db, user(RUNNER), NEW, ELSEWHERE, organization_id=90)
    db.add(OrganizationCluster(organization_id=LOCAL, cluster_id=NEW, registered_by=None))
    await db.commit()
    assert (await register(db, user(RUNNER), NEW, ELSEWHERE)).organization_name == "Own"


# ── moving it later ──────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def shares(monkeypatch):
    async def _safe(*_a, **_k):
        return None

    monkeypatch.setattr("app.services.shared_cluster_audit.assert_cluster_safe_to_share", _safe)
    monkeypatch.setattr(cluster_registration, "assert_cluster_safe_to_share", _safe)


@pytest.mark.parametrize("role", ["member", "tenant"])
async def test_a_row_somebody_else_wrote_does_not_move_an_own_name_cluster(shares, role) -> None:
    db = await world()
    await _join(db, LOCAL, LONER, role)
    assert await org_scope.reconcile_personal_clusters(db, LONER) == 0
    assert await _holders(db, "alone") == [(None, LONER)]


async def test_an_organization_they_created_still_collects_their_own_name_clusters(shares) -> None:
    db = await _with_an_own_organization(LONER)
    await _join(db, LOCAL, LONER, "member")
    await _join(db, SECOND, LONER, "partner")
    assert await org_scope.reconcile_personal_clusters(db, LONER) == 1
    assert await _holders(db, "alone") == [(90, LONER)]


async def test_a_pushed_partner_row_does_not_move_an_own_name_cluster(shares) -> None:
    db = await _pushed(LONER)
    assert await org_scope.reconcile_personal_clusters(db, LONER) == 0
    assert await _holders(db, "alone") == [(None, LONER)]


# ── a partner row somebody else's API key wrote ──────────────────────────────────────────────────


async def test_somebody_made_a_partner_unasked_has_to_say_who_the_cluster_belongs_to(register, vault, audits) -> None:
    db = await _pushed(STRANGER)
    offered = await _places(db, STRANGER)
    assert offered.default is None, "nothing is assumed"
    assert _listed(offered) == [(None, None), (PUSHED, "Pushed Inc")]
    assert offered.options[1].runs and offered.options[1].added_by == "An integration", "any key can write it"
    before = {path: dict(record) for path, record in vault.records.items()}

    detail = await _refused(register(db, user(STRANGER), NEW, ELSEWHERE), 409)

    assert "Choose who" in detail and vault.records == before and audits == [] and await _holders(db) == []


@pytest.mark.parametrize("fields, holder", [({"own_name": True}, None), ({"organization_id": PUSHED}, PUSHED)])
async def test_what_they_say_is_what_happens(register, fields, holder) -> None:
    db = await _pushed(STRANGER)
    answer = await register(db, user(STRANGER), NEW, ELSEWHERE, **fields)
    assert await _holders(db) == [(holder, STRANGER)] and answer.own_name == (holder is None)
    assert await _reaches(db, RUNNER) == (holder == PUSHED)
    again = await register(db, user(STRANGER), NEW, ELSEWHERE)
    assert again.organization_id == holder and await _holders(db) == [(holder, STRANGER)], "asked once per cluster"


async def test_a_teammate_who_first_kept_it_may_still_hand_it_to_the_organization_they_run(register, shares) -> None:
    db = await _pushed(STRANGER)
    await register(db, user(STRANGER), NEW, ELSEWHERE, own_name=True)
    await register(db, user(STRANGER), NEW, ELSEWHERE, organization_id=PUSHED)
    assert await _holders(db) == [(PUSHED, STRANGER)]


async def test_an_older_pushed_organization_does_not_come_before_their_own(register) -> None:
    db = await _pushed(STRANGER, base=await _with_an_own_organization(STRANGER))
    offered = await _places(db, STRANGER)
    assert offered.default is None and _listed(offered) == [(90, "Own"), (None, None), (PUSHED, "Pushed Inc")]
    await _refused(register(db, user(STRANGER), NEW, ELSEWHERE), 409)


async def test_a_partner_row_in_a_local_organization_has_to_say_too(register, shares) -> None:
    """An approved Full Access request writes it, for whoever asked to see one cluster, and so does an
    Administrator. Neither says the person's own clusters belong there."""
    db = await world()
    await _join(db, LOCAL, LONER, "partner")
    assert (await _places(db, LONER)).default is None
    await _refused(register(db, user(LONER), NEW, ELSEWHERE), 409)
    assert await org_scope.reconcile_personal_clusters(db, LONER) == 0
    assert await _holders(db, "alone") == [(None, LONER)]


async def test_whoever_runs_a_synced_organization_has_to_say_as_well(register) -> None:
    db = await world()
    assert _listed(await _places(db, SYNCED_RUNNER)) == [(None, None), (SYNCED, "Synced Team")]
    await _refused(register(db, user(SYNCED_RUNNER), NEW, ELSEWHERE), 409)
    await register(db, user(SYNCED_RUNNER), NEW, ELSEWHERE, organization_id=SYNCED)
    assert await _holders(db) == [(SYNCED, SYNCED_RUNNER)]


async def test_a_seller_does_not_register_into_a_buyers_organization(register) -> None:
    """Provisioning stamps the seller as the creator of the buyer organization it makes."""
    db = await world()
    db.add(Organization(id=70, name="Buyer", slug="buyer", source="orcahub", external_id="ext-b",
                        api_key_id="oak_seller", created_by=STRANGER))
    await db.commit()
    assert _listed(await _places(db, STRANGER)) == [(None, None)]
    await register(db, user(STRANGER), NEW, ELSEWHERE)
    assert await _holders(db) == [(None, STRANGER)]


async def test_their_own_name_may_be_kept_after_they_created_an_organization(register) -> None:
    db = await world()
    await register(db, user(STRANGER), NEW, ELSEWHERE)
    db.add(Organization(id=90, name="Own", slug="own", source="local", created_by=STRANGER))
    await db.commit()
    await register(db, user(STRANGER), NEW, ELSEWHERE, own_name=True)
    assert await _holders(db) == [(None, STRANGER)]


async def test_own_name_picked_on_an_outdated_page_is_not_silently_replaced(register) -> None:
    db = await _with_an_own_organization(STRANGER)
    assert "Reload" in await _refused(register(db, user(STRANGER), NEW, ELSEWHERE, own_name=True), 409)
    assert await _holders(db) == []


def test_a_request_names_one_place() -> None:
    with pytest.raises(ValidationError):
        ClusterRegisterRequest(
            cluster_id=NEW, display_name="x", endpoint=ELSEWHERE, organization_id=LOCAL, own_name=True)


# ── registering a held cluster again, rule by rule ─────────────────────────────────────────────
def _place(organization_id, name, *, runs=True):
    return registration_organization.Place(organization_id, name, runs)


def _offered(*options, default=None):
    return registration_organization.Places(default, tuple(options), True)


OWN = registration_organization.OWN_NAME
TEAM, SECOND_TEAM = _place(10, "Team"), _place(11, "Second")


@pytest.mark.parametrize("chosen, offered, rows, asked, expected", [
    pytest.param(None, _offered(OWN, default=OWN), [(20, None, "orcahub", "Buyer")], False, (20, "Buyer"),
                 id="only a sale is left of it: it stays with that organization"),
    pytest.param(TEAM, _offered(TEAM, OWN, default=TEAM), [(None, LONER, None, None)], True, (None, None),
                 id="somebody else's own-name cluster never moves to the organization of who repeats it"),
    pytest.param(TEAM, _offered(TEAM, OWN, default=TEAM), [(10, RUNNER, "local", "Team"), (None, RUNNER, None, None)],
                 False, (10, "Team"), id="held twice by one person: the organization comes first"),
    pytest.param(None, _offered(TEAM, OWN), [(10, RUNNER, "local", "Team"), (None, RUNNER, None, None)],
                 False, (10, "Team"), id="and it stays there when they named nothing"),
    pytest.param(SECOND_TEAM, _offered(TEAM, SECOND_TEAM, default=TEAM),
                 [(10, RUNNER, "local", "Team"), (11, RUNNER, "local", "Second")], True, (11, "Second"),
                 id="two of their organizations hold it: the one they named"),
    pytest.param(OWN, _offered(OWN, default=OWN), [(10, RUNNER, "local", "Team")], True, (10, "Team"),
                 id="they left the organization that holds it: having registered it once gives nothing back"),
])
def test_registering_again_keeps_the_holder(chosen, offered, rows, asked, expected) -> None:
    place = registration_organization.keep_the_holder(chosen, offered, rows, email=RUNNER, asked=asked)
    assert (place.organization_id, place.name) == expected


def test_a_cluster_of_the_organization_is_not_taken_out_beside_somebody_elses_own_name() -> None:
    rows = [(10, RUNNER, "local", "Team"), (None, LONER, None, None)]
    with pytest.raises(HTTPException) as refused:
        registration_organization.keep_the_holder(OWN, _offered(TEAM, OWN), rows, email=RUNNER, asked=True)
    assert refused.value.status_code == 409 and "already belongs to Team" in refused.value.detail


def test_the_answer_names_the_organization_that_got_the_cluster() -> None:
    destination = registration_organization.Destination(TEAM, _offered(TEAM, default=TEAM))
    assert destination.sentence(under_own_name=False) == "The cluster belongs to Team."
