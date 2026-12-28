"""A cluster its registrant kept for "Your account only" moves only when they move it.

An own-name row also stands for somebody who had no organization yet, and those clusters follow them
into the one they connect. Told apart by nothing, a cluster kept away from an organization on purpose
moved there with the next API key or member list, to everybody who runs it.
"""

from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select, update

from app.core import org_scope
from app.models.db_models import Organization, OrganizationCluster
from app.services import integration_cluster_rebind
from app.services.organization_service import OrganizationService
from tests._cluster_access_world import LOCAL, MEMBER, OTHER_RUNNER, RUNNER, SECOND, STRANGER, admin, user
from tests.test_a_new_cluster_belongs_where_its_registrant_chose import (  # noqa: F401
    NEW, PUSHED, _holders, _pushed, _with_an_own_organization, shares, world,
)
from tests.test_a_server_is_registered_once import ELSEWHERE, audits, register, servers, vault  # noqa: F401
from tests.test_an_integration_push_rebinds_only_its_creators_clusters import (  # noqa: F401
    CREATOR, _bound, _db, _key, _member, _sync,
)
from tests.test_an_integration_push_rebinds_only_its_creators_clusters import world as sync_world  # noqa: F401


async def _kept(db, cluster=NEW):
    """Whether the own-name row says that it was a choice. None when there is no such row."""
    return (await db.execute(
        select(OrganizationCluster.own_name_chosen).where(
            OrganizationCluster.cluster_id == cluster, OrganizationCluster.organization_id.is_(None)
        ).execution_options(populate_existing=True)
    )).scalar_one_or_none()


async def _creates_an_organization(db, who, number=90):
    db.add(Organization(id=number, name="Own", slug="own", source="local", created_by=who))
    await db.commit()


# ── the choice is kept ───────────────────────────────────────────────────────────────────────────


async def test_a_cluster_kept_from_an_organization_stays_when_they_create_an_api_key(register, shares) -> None:
    db = await _pushed(STRANGER, base=await _with_an_own_organization(STRANGER))
    await register(db, user(STRANGER), NEW, ELSEWHERE, own_name=True)
    assert await org_scope.reconcile_personal_clusters(db, STRANGER) == 0
    assert await _holders(db) == [(None, STRANGER)]


async def test_a_member_list_from_orcahub_does_not_move_it_either(register, shares) -> None:
    db = await _pushed(STRANGER)
    await register(db, user(STRANGER), NEW, ELSEWHERE, own_name=True)
    assert await org_scope.reconcile_personal_clusters(db, STRANGER, organization_id=PUSHED) == 0
    assert await _holders(db) == [(None, STRANGER)]


@pytest.mark.parametrize("chosen, home", [(True, None), (False, 1)], ids=["kept", "never-asked"])
async def test_the_whole_sync_leaves_a_kept_cluster_alone(sync_world, chosen, home) -> None:
    db = await _db()
    row = (await db.execute(
        select(OrganizationCluster).where(OrganizationCluster.cluster_id == "creator-cluster")
    )).scalar_one()
    row.own_name_chosen = chosen
    await db.commit()
    await _sync(db, _key(), [_member(CREATOR, "PARTNER")])
    assert (await _bound(db))["creator-cluster"] == home
    assert len(sync_world["shares"]) == len(sync_world["log"].calls) == (0 if chosen else 1)


async def test_a_push_looks_nothing_up_for_somebody_who_only_kept_theirs(monkeypatch) -> None:
    async def _asked(*_a, **_k):
        raise AssertionError("there is nothing to move")

    monkeypatch.setattr(integration_cluster_rebind, "claimed_organization_count", _asked)
    db = await world()
    db.add(OrganizationCluster(organization_id=None, cluster_id=NEW, registered_by=STRANGER, own_name_chosen=True))
    await db.commit()
    assert await integration_cluster_rebind.rebind_creator_clusters(
        db, STRANGER, [], api_key_id="oak_x", creator=STRANGER, roles=_asked, pushed_organizations=("ext",)
    ) == 0


async def test_only_the_kept_one_of_several_stays(register, shares) -> None:
    db = await world()
    await register(db, user(STRANGER), "before-any", ELSEWHERE)
    await _creates_an_organization(db, STRANGER)
    await register(db, user(STRANGER), NEW, ELSEWHERE.replace("99", "98"), organization_id=90)
    db.add(OrganizationCluster(organization_id=None, cluster_id="kept", registered_by=STRANGER, own_name_chosen=True))
    await db.commit()
    assert await org_scope.reconcile_personal_clusters(db, STRANGER) == 1
    assert await _holders(db, "before-any") == [(90, STRANGER)] and await _holders(db, "kept") == [(None, STRANGER)]


# ── what was no choice still follows its owner ───────────────────────────────────────────────────


@pytest.mark.parametrize("fields", [{}, {"own_name": True}], ids=["a-script", "the-page"])
async def test_with_no_other_place_it_follows_them_into_their_organization(register, shares, fields) -> None:
    """The page sends the one place it states. Connecting OrcaHub later is how these get their home."""
    db = await world()
    answer = await register(db, user(STRANGER), NEW, ELSEWHERE, **fields)
    assert await _kept(db) is False and "OrcaHub" in answer.message
    await _creates_an_organization(db, STRANGER)
    assert await org_scope.reconcile_personal_clusters(db, STRANGER) == 1
    assert await _holders(db) == [(90, STRANGER)]


async def test_a_default_nobody_picked_is_no_choice(register) -> None:
    db = await world()
    await register(db, user(MEMBER), NEW, ELSEWHERE)
    assert await _kept(db) is False


# ── registering it again ─────────────────────────────────────────────────────────────────────────


async def test_a_choice_made_later_counts_and_silence_does_not_undo_it(register) -> None:
    db = await world()
    await register(db, user(MEMBER), NEW, ELSEWHERE)
    await register(db, user(MEMBER), NEW, ELSEWHERE, own_name=True)
    assert await _kept(db) is True
    await register(db, user(MEMBER), NEW, ELSEWHERE)
    assert await _kept(db) is True


async def test_an_organization_created_since_does_not_take_a_kept_cluster_when_nothing_is_sent(
    register, shares
) -> None:
    db = await world()
    await register(db, user(MEMBER), NEW, ELSEWHERE, own_name=True)
    await _creates_an_organization(db, MEMBER)
    answer = await register(db, user(MEMBER), NEW, ELSEWHERE)
    assert await _holders(db) == [(None, MEMBER)] and answer.own_name


async def test_keeping_it_from_the_only_organization_they_have_is_a_choice(register) -> None:
    db = await world()
    await register(db, user(STRANGER), NEW, ELSEWHERE)
    await _creates_an_organization(db, STRANGER)
    await register(db, user(STRANGER), NEW, ELSEWHERE, own_name=True)
    assert await _kept(db) is True


async def test_an_administrator_registering_it_again_changes_nothing_about_the_choice(register) -> None:
    db = await world()
    await register(db, user(MEMBER), NEW, ELSEWHERE)
    await register(db, admin(), NEW, ELSEWHERE, own_name=True)
    assert await _kept(db) is False


# ── moving it on purpose ─────────────────────────────────────────────────────────────────────────


async def test_they_can_still_hand_it_over_themselves(register, shares) -> None:
    db = await _pushed(STRANGER)
    await register(db, user(STRANGER), NEW, ELSEWHERE, own_name=True)
    await register(db, user(STRANGER), NEW, ELSEWHERE, organization_id=PUSHED)
    row = (await db.execute(select(OrganizationCluster).where(OrganizationCluster.cluster_id == NEW))).scalar_one()
    assert (row.organization_id, row.own_name_chosen) == (PUSHED, False)


@pytest.fixture
def bind(shares, monkeypatch):
    async def _safe(*_a, **_k):
        return None

    monkeypatch.setattr("app.services.organization_service.assert_cluster_safe_to_share", _safe)

    async def _bind(db, organization, **by):
        await OrganizationService(db).bind_cluster(organization, NEW, **by)

    return _bind


async def _holds_a_kept_one(who):
    """`who` created organization 90 and kept a cluster from it."""
    db = await _with_an_own_organization(who)
    db.add(OrganizationCluster(organization_id=None, cluster_id=NEW, registered_by=who, own_name_chosen=True))
    await db.commit()
    return db


@pytest.mark.parametrize("pushed_into", [None, 90, LOCAL], ids=["an-api-key", "their-other-one", "the-same-one"])
async def test_given_to_one_organization_it_reaches_no_other(bind, pushed_into) -> None:
    """The own-name row left beside it goes away. It is not moved to the organization they created."""
    db = await _holds_a_kept_one(RUNNER)
    await bind(db, LOCAL, registered_by=RUNNER)
    assert await org_scope.reconcile_personal_clusters(db, RUNNER, organization_id=pushed_into) == 0
    assert await _holders(db) == [(LOCAL, RUNNER)]


async def test_a_push_finds_the_row_left_beside_the_organization(bind) -> None:
    db = await _holds_a_kept_one(RUNNER)
    assert not await integration_cluster_rebind._has_unbound_clusters(db, RUNNER)
    await bind(db, LOCAL, registered_by=RUNNER)
    assert await integration_cluster_rebind._has_unbound_clusters(db, RUNNER)


async def test_taken_back_out_of_the_organization_it_is_theirs_alone_again(bind) -> None:
    db = await _holds_a_kept_one(RUNNER)
    await bind(db, 90, registered_by=RUNNER)
    assert await OrganizationService(db).unbind_cluster(90, NEW)
    assert await org_scope.reconcile_personal_clusters(db, RUNNER) == 0
    assert await _holders(db) == [(None, RUNNER)]


@pytest.mark.parametrize("by", [
    {"registered_by": None, "granted_by": admin().email}, {"registered_by": OTHER_RUNNER},
], ids=["an-administrator", "another-holder"])
async def test_somebody_elses_bind_does_not_speak_for_them(bind, by) -> None:
    db = await _holds_a_kept_one(RUNNER)
    await bind(db, SECOND, **by)
    assert await org_scope.reconcile_personal_clusters(db, RUNNER) == 0
    assert (None, RUNNER) in await _holders(db)


# ── a registration that was still running ────────────────────────────────────────────────────────


@pytest.mark.parametrize("meanwhile, given, left", [
    ({"own_name_chosen": True}, False, [(None, STRANGER)]),
    ({"own_name_chosen": True}, True, [(PUSHED, STRANGER)]),
    ({"organization_id": PUSHED}, False, [(PUSHED, STRANGER)]),
], ids=["kept", "kept-then-given", "picked-another"])
async def test_what_a_registration_decided_while_it_waited_counts(shares, monkeypatch, meanwhile, given, left) -> None:
    db = await _pushed(STRANGER, base=await _with_an_own_organization(STRANGER))
    db.add(OrganizationCluster(organization_id=None, cluster_id=NEW, registered_by=STRANGER))
    await db.commit()

    @asynccontextmanager
    async def _after_the_registration(session, _cluster):
        await session.execute(
            update(OrganizationCluster).where(OrganizationCluster.cluster_id == NEW).values(**meanwhile)
            .execution_options(synchronize_session=False)
        )
        if given:
            session.add(OrganizationCluster(organization_id=PUSHED, cluster_id=NEW, registered_by=STRANGER))
            await session.flush()
        yield

    monkeypatch.setattr("app.services.shared_cluster_audit.serialize_cluster_share", _after_the_registration)
    assert await org_scope.reconcile_personal_clusters(db, STRANGER) == 0
    assert await _holders(db) == left
