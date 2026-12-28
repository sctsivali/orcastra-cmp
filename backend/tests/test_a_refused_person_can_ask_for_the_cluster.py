"""Someone refused a registered cluster can ask for it, and only whoever runs it can answer.

The refusal itself stays. A request ends in a view-only grant on that cluster, in a partner row of the
organization that registered it, or in nothing. Real rows on SQLite, real services.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.models.cluster_access_models import ClusterAccessRequest, ClusterViewer
from app.models.cluster_registration_models import ClusterRegistration
from app.models.db_models import IdentityBinding, Organization, OrganizationCluster, OrganizationMember, OrganizationOwnerKey
from app.services.cluster_access import common, listing, requests, sweeper
from tests._cluster_access_world import (
    ASKER, ISSUER, LOCAL, LONER, MEMBER, OTHER_RUNNER, RUNNER, SECOND, STRANGER, SYNCED, SYNCED_RUNNER, TENANT,
    admin, user, world,
)

NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def audits(monkeypatch):
    seen = []
    monkeypatch.setattr(requests.activity_logger, "log_activity", lambda **kw: seen.append(kw))
    monkeypatch.setattr(sweeper, "kick", lambda: None)
    return seen


async def _refused(call, status, code):
    with pytest.raises(HTTPException) as caught:
        await call
    assert (caught.value.status_code, caught.value.detail["error"]) == (status, code), caught.value.detail
    assert caught.value.detail["message"].strip().endswith("."), "a refusal says what to do in a sentence"
    return caught.value.detail


async def _role(db, org, email):
    return await db.scalar(select(OrganizationMember.role).where(
        OrganizationMember.organization_id == org, OrganizationMember.user_email == email
    ))


async def _viewers(db):
    return [(v.cluster_id, v.user_email, v.organization_id, v.registrant)
            for v in (await db.execute(select(ClusterViewer))).scalars().all()]


# ── asking ─────────────────────────────────────────────────────────────────────────────────────

async def test_asking_records_who_asked_and_a_code_to_compare(audits) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    assert (row.state, row.requester_email, row.registration_id) == ("pending", ASKER, "reg-lab")
    assert (row.requester_issuer, row.requester_subject) == (ISSUER, f"sub-{ASKER.lower()}")
    assert row.match_code.strip()
    assert timedelta(days=13) < row.expires_at.replace(tzinfo=timezone.utc) - NOW < timedelta(days=15)
    assert [a["action"] for a in audits] == ["cluster.access.request"]


async def test_asking_twice_is_one_request() -> None:
    db = await world()
    first = await requests.create(db, user(ASKER), "lab")
    again = await requests.create(db, user(ASKER.lower()), "lab")
    assert again.id == first.id
    assert len((await db.execute(select(ClusterAccessRequest))).scalars().all()) == 1


async def test_each_person_has_their_own_request_and_their_own_answer() -> None:
    db = await world()
    first = await requests.create(db, user(ASKER), "lab")
    second = await requests.create(db, user(STRANGER), "lab")
    assert (first.requester_email, second.requester_email) == (ASKER, STRANGER) and first.id != second.id
    await requests.decline(db, user(RUNNER), first.id)
    await requests.approve(db, user(RUNNER), second.id, "view")
    assert (first.state, second.state) == ("declined", "approved")
    assert (await db.execute(select(ClusterViewer.user_email))).scalars().all() == [STRANGER]


@pytest.mark.parametrize("cluster, status, code", [
    ("nowhere", 404, "cluster_not_registered"),
    ("sold", 409, "cluster_has_no_runner"),
])
async def test_a_cluster_nobody_runs_cannot_be_asked_for(cluster, status, code) -> None:
    await _refused(requests.create(await world(), user(ASKER), cluster), status, code)


@pytest.mark.parametrize("left", [
    ClusterRegistration(cluster_id="half", registration_id="reg-half"),
    OrganizationCluster(organization_id=LOCAL, cluster_id="half", registered_by=RUNNER),
], ids=["registered-without-an-owner", "owned-without-a-registration"])
async def test_what_a_failed_registration_leaves_reads_as_not_registered(left) -> None:
    db = await world()
    db.add(left)
    await db.commit()
    await _refused(requests.create(db, user(ASKER), "half"), 404, "cluster_not_registered")
    with_another_name = requests.create(db, user(ASKER), "half", asked_as="typed")
    await _refused(with_another_name, 409, "cluster_has_no_runner")


@pytest.mark.parametrize("email, cluster, code", [
    (RUNNER, "lab", "already_has_access"),
    (LONER, "alone", "already_has_access"),
    (MEMBER, "lab", "already_member"),
    (TENANT, "lab", "already_member"),
])
async def test_someone_already_inside_is_told_so(email, cluster, code) -> None:
    await _refused(requests.create(await world(), user(email), cluster), 409, code)


async def test_a_partner_who_did_not_register_it_runs_it_already() -> None:
    db = await world()
    db.add(OrganizationMember(organization_id=LOCAL, user_email=ASKER, role="partner"))
    await db.commit()
    await _refused(requests.create(db, user(ASKER), "lab"), 409, "already_has_access")


async def test_a_role_in_an_organization_that_does_not_run_it_is_no_reason_to_refuse() -> None:
    db = await world()
    db.add(OrganizationMember(organization_id=SECOND, user_email=ASKER, role="member"))
    await db.commit()
    assert (await requests.create(db, user(ASKER), "lab")).state == "pending"


async def test_an_administrator_has_nothing_to_ask_for() -> None:
    await _refused(requests.create(await world(), admin(), "lab"), 409, "already_has_access")


async def test_a_person_sends_five_requests_a_day_at_most() -> None:
    db = await world()
    for n in range(6):
        db.add(OrganizationCluster(organization_id=LOCAL, cluster_id=f"c{n}", registered_by=RUNNER))
        db.add(ClusterRegistration(cluster_id=f"c{n}", registration_id=f"reg-c{n}"))
    await db.commit()
    for n in range(5):
        await requests.create(db, user(ASKER), f"c{n}")
    detail = await _refused(requests.create(db, user(ASKER), "c5"), 429, "too_many_requests")
    oldest = await db.scalar(select(ClusterAccessRequest).where(ClusterAccessRequest.cluster_id == "c0"))
    again_at = oldest.created_at.replace(tzinfo=timezone.utc) + timedelta(days=1)
    assert datetime.fromisoformat(detail["retry_at"]) == again_at
    await requests.create(db, user(STRANGER), "c5")
    oldest.created_at = NOW - timedelta(hours=25)
    await db.commit()
    await requests.create(db, user(ASKER), "c5")


async def test_a_declined_person_waits_a_day() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await requests.decline(db, user(RUNNER), row.id)
    detail = await _refused(requests.create(db, user(ASKER), "lab"), 409, "declined_recently")
    assert detail["retry_at"]
    await requests.create(db, user(STRANGER), "lab")
    await requests.create(db, user(ASKER), "shared")
    row.decided_at = NOW - timedelta(hours=25)
    await db.commit()
    assert (await requests.create(db, user(ASKER), "lab")).id != row.id


# ── who answers ────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("caller", [STRANGER, MEMBER, TENANT, ASKER, SYNCED_RUNNER])
async def test_only_whoever_runs_the_cluster_answers(caller) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    for call in (
        lambda: requests.approve(db, user(caller), row.id, "view"),
        lambda: requests.approve(db, user(caller), row.id, "full"),
        lambda: requests.decline(db, user(caller), row.id),
        lambda: requests.retry(db, user(caller), row.id),
    ):
        # 404, so an outsider cannot tell a request they may not see from one that does not exist.
        await _refused(call(), 404, "request_not_found")
    assert row.state == "pending" and await _viewers(db) == []


async def test_a_sale_does_not_make_the_buyer_a_runner() -> None:
    db = await world()
    db.add(OrganizationCluster(organization_id=SECOND, cluster_id="lab", registered_by=None))
    await db.commit()
    row = await requests.create(db, user(ASKER), "lab")
    await _refused(requests.approve(db, user(OTHER_RUNNER), row.id, "view"), 404, "request_not_found")


async def test_an_approver_who_lost_the_role_is_refused() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    member = (await db.execute(select(OrganizationMember).where(OrganizationMember.user_email == RUNNER))).scalar_one()
    member.role = "tenant"
    await db.commit()
    await _refused(requests.approve(db, user(RUNNER), row.id, "full"), 404, "request_not_found")


async def test_the_first_answer_settles_it() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "shared")
    await requests.approve(db, user(RUNNER), row.id, "view")
    await _refused(requests.approve(db, user(OTHER_RUNNER), row.id, "full"), 404, "request_not_found")
    await _refused(requests.approve(db, user(RUNNER), row.id, "view"), 409, "already_answered")
    await _refused(requests.decline(db, user(RUNNER), row.id), 409, "already_answered")
    assert await _viewers(db) == [("shared", ASKER, LOCAL, None)]


# ── View Only ──────────────────────────────────────────────────────────────────────────────────

async def test_view_only_is_a_grant_on_that_cluster_and_no_membership(audits) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "view")
    assert (row.state, row.level, row.decided_by) == ("approved", "view", SYNCED_RUNNER)
    assert await _viewers(db) == [("synced", ASKER, SYNCED, None)]
    assert await _role(db, SYNCED, ASKER) is None, "OrcaHub's roster is not touched"
    assert audits[-1]["action"] == "cluster.access.approve" and audits[-1]["details"]["level"] == "view"


async def test_an_administrator_may_give_view_only() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    await requests.approve(db, admin(), row.id, "view")
    assert await _viewers(db) == [("synced", ASKER, SYNCED, None)]


async def test_a_cluster_without_an_organization_offers_view_only() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "alone")
    await _refused(requests.approve(db, user(LONER), row.id, "full"), 409, "no_organization")
    await requests.approve(db, user(LONER), row.id, "view")
    assert await _viewers(db) == [("alone", ASKER, None, LONER)]


async def test_view_only_is_pointless_for_someone_who_already_reaches_the_cluster() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    db.add(OrganizationMember(organization_id=SECOND, user_email=ASKER, role="partner"))
    db.add(OrganizationCluster(organization_id=SECOND, cluster_id="lab", registered_by=None, granted_by="ops@x.test"))
    await db.commit()
    await _refused(requests.approve(db, user(RUNNER), row.id, "view"), 409, "already_reaches")


async def test_view_only_is_removed_by_whoever_runs_the_cluster(audits) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), row.id, "view")
    viewer = (await db.execute(select(ClusterViewer))).scalar_one()
    await _refused(requests.remove_viewer(db, user(OTHER_RUNNER), viewer.id), 404, "viewer_not_found")
    await requests.remove_viewer(db, user(RUNNER), viewer.id)
    assert await _viewers(db) == [] and audits[-1]["action"] == "cluster.access.remove"
    assert (row.state, row.reason) == ("expired", "removed"), "they can ask again at once"


async def test_a_request_whose_view_only_was_removed_gives_nothing_any_more() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), row.id, "view")
    await requests.remove_viewer(db, user(RUNNER), await db.scalar(select(ClusterViewer.id)))
    await _refused(requests.approve(db, user(RUNNER), row.id, "full"), 409, "already_answered")
    assert await _role(db, LOCAL, ASKER) is None


async def test_raising_one_person_on_one_cluster_leaves_every_other_grant() -> None:
    db = await world()
    rows = [await requests.create(db, user(who), cluster)
            for who, cluster in ((ASKER, "shared"), (STRANGER, "lab"), (ASKER, "lab"))]
    for row in rows:
        await requests.approve(db, user(RUNNER), row.id, "view")
    await requests.approve(db, user(RUNNER), rows[2].id, "full")
    assert sorted((cluster, who) for cluster, who, *_ in await _viewers(db)) == [("lab", STRANGER), ("shared", ASKER)]


async def test_view_only_of_a_cluster_in_somebodys_own_name_is_theirs_to_remove() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "alone")
    await requests.approve(db, user(LONER), row.id, "view")
    viewer = await db.scalar(select(ClusterViewer.id))
    for other in (RUNNER, ASKER):
        await _refused(requests.remove_viewer(db, user(other), viewer), 404, "viewer_not_found")
    await requests.remove_viewer(db, user(LONER), viewer)
    assert await _viewers(db) == []


async def test_an_administrator_removes_any_view_only() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), row.id, "view")
    await requests.remove_viewer(db, admin(), await db.scalar(select(ClusterViewer.id)))
    assert await _viewers(db) == []


# ── Full Access ────────────────────────────────────────────────────────────────────────────────

async def test_full_access_to_a_local_organization_is_a_partner_row_at_once(audits) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), row.id, "full")
    assert (row.state, row.level, row.organization_id) == ("approved", "full", LOCAL)
    assert audits[-1]["details"]["waits_for_orcahub"] is False
    assert await _role(db, LOCAL, ASKER) == "partner"


async def test_full_access_replaces_view_only() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), row.id, "view")
    await requests.approve(db, user(RUNNER), row.id, "full")
    assert (row.state, row.level) == ("approved", "full")
    assert await _viewers(db) == [] and await _role(db, LOCAL, ASKER) == "partner"


async def test_full_access_never_raises_an_existing_row() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    db.add(OrganizationMember(organization_id=LOCAL, user_email=ASKER, role="tenant"))
    await db.commit()
    await _refused(requests.approve(db, user(RUNNER), row.id, "full"), 409, "already_member")
    assert await _role(db, LOCAL, ASKER) == "tenant"


async def test_full_access_to_a_synced_organization_waits_for_orcahub(audits) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "full")
    assert (row.state, row.organization_id, row.round) == ("delivering", SYNCED, 1)
    assert audits[-1]["details"]["waits_for_orcahub"] is True
    assert await _role(db, SYNCED, ASKER) is None, "the row is OrcaHub's to write"


async def test_an_administrator_cannot_give_full_access_to_a_synced_organization() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    await _refused(requests.approve(db, admin(), row.id, "full"), 403, "needs_partner")
    await requests.decline(db, admin(), row.id)
    assert row.state == "declined"


async def test_an_administrator_names_the_organization_when_two_registered_the_cluster() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "shared")
    await _refused(requests.approve(db, admin(), row.id, "full"), 409, "choose_organization")
    await _refused(requests.approve(db, admin(), row.id, "full", SYNCED), 409, "choose_organization")
    await requests.approve(db, admin(), row.id, "full", SECOND)
    assert await _role(db, SECOND, ASKER) == "partner" and await _role(db, LOCAL, ASKER) is None


async def test_a_raise_goes_to_the_organization_that_gave_view_only() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "shared")
    await requests.approve(db, user(OTHER_RUNNER), row.id, "view")
    await requests.approve(db, admin(), row.id, "full")
    assert await _role(db, SECOND, ASKER) == "partner" and await _role(db, LOCAL, ASKER) is None
    await _refused(requests.approve(db, admin(), row.id, "full"), 409, "already_answered")


async def test_somebody_made_a_partner_meanwhile_is_not_added_twice() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    db.add(OrganizationMember(organization_id=LOCAL, user_email=ASKER, role="partner"))
    await db.commit()
    await requests.approve(db, user(RUNNER), row.id, "full")
    assert (row.state, row.level) == ("approved", "full")
    rows = await db.execute(select(OrganizationMember.role).where(OrganizationMember.user_email == ASKER))
    assert rows.scalars().all() == ["partner"]


@pytest.mark.parametrize("lost", ["external_id", "api_key_id"])
async def test_full_access_needs_the_organization_to_be_connected(lost) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    setattr(await db.get(Organization, SYNCED), lost, None)
    await db.commit()
    await _refused(requests.approve(db, user(SYNCED_RUNNER), row.id, "full"), 409, "not_connected")
    assert row.state == "pending"


async def test_full_access_to_an_organization_deleted_meanwhile_is_refused(monkeypatch) -> None:
    """The deletion commits after the caller was found to run the organization, before it is read."""
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    role_of = requests.member_role

    async def then_it_is_deleted(*args) -> Any:
        role = await role_of(*args)
        for model in (OrganizationMember, OrganizationCluster, OrganizationOwnerKey):
            await db.execute(delete(model).where(model.organization_id == SYNCED))
        await db.execute(delete(Organization).where(Organization.id == SYNCED))
        db.sync.expire_all()
        return role

    monkeypatch.setattr(requests, "member_role", then_it_is_deleted)
    await _refused(requests.approve(db, user(SYNCED_RUNNER), row.id, "full"), 409, "cluster_changed")
    await db.rollback()
    assert row.state == "pending"


async def _cluster_lost(db, _row) -> None:
    binding = await db.scalar(select(OrganizationCluster).where(
        OrganizationCluster.cluster_id == "shared", OrganizationCluster.organization_id == LOCAL))
    await db.delete(binding)


async def _declined(_db, row) -> None:
    row.state = "declined"


async def _made_full(_db, row) -> None:
    row.state, row.level = "approved", "full"


@pytest.mark.parametrize("meanwhile, status, code", [
    (_cluster_lost, 404, "request_not_found"), (_declined, 409, "already_answered"),
    (_made_full, 409, "already_answered"),
])
async def test_what_changed_while_the_organization_was_locked_counts(monkeypatch, meanwhile, status, code) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "shared")

    @asynccontextmanager
    async def _late(_db, _organization_id):
        await meanwhile(db, row)
        await db.commit()
        yield

    monkeypatch.setattr(requests, "_roster_write", _late)
    await _refused(requests.approve(db, admin(), row.id, "full", LOCAL), status, code)
    assert await _role(db, LOCAL, ASKER) is None


# ── a request that no longer means what it meant ───────────────────────────────────────────────

async def test_an_expired_request_cannot_be_approved() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    row.expires_at = NOW - timedelta(minutes=1)
    await db.commit()
    await _refused(requests.approve(db, user(RUNNER), row.id, "full"), 409, "request_expired")
    assert row.state == "expired" and await _role(db, LOCAL, ASKER) is None


async def test_a_cluster_registered_again_since_needs_a_new_request() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    old = (await db.execute(select(ClusterRegistration).where(ClusterRegistration.cluster_id == "lab"))).scalar_one()
    old.ended_at = NOW
    db.add(ClusterRegistration(cluster_id="lab", registration_id="reg-lab-2"))
    await db.commit()
    await _refused(requests.approve(db, user(RUNNER), row.id, "view"), 409, "cluster_changed")
    assert row.state == "expired" and await _viewers(db) == []


async def _bound_to(db, subject) -> None:
    row = (await db.execute(select(IdentityBinding).where(IdentityBinding.email == ASKER.lower()))).scalar_one()
    if subject is None:
        await db.delete(row)
    else:
        row.subject = subject
    await db.commit()


@pytest.mark.parametrize("subject", ["somebody-else", None], ids=["another-account", "reset-and-not-signed-in-since"])
async def test_an_address_that_now_belongs_to_another_account_gets_nothing(subject, monkeypatch) -> None:
    monkeypatch.setattr(common.get_settings(), "identity_binding_enabled", True)
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await _bound_to(db, subject)
    for level in ("view", "full"):
        row.state = "pending"
        await db.commit()
        await _refused(requests.approve(db, user(RUNNER), row.id, level), 409, "identity_changed")
    assert await _viewers(db) == [] and await _role(db, LOCAL, ASKER) is None


async def test_a_deployment_that_binds_no_identities_answers_without_a_binding(monkeypatch) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await _bound_to(db, None)
    monkeypatch.setattr(common.get_settings(), "identity_binding_enabled", False)
    await requests.approve(db, user(RUNNER), row.id, "view")
    assert len(await _viewers(db)) == 1


# ── what each side reads ───────────────────────────────────────────────────────────────────────

async def test_the_requester_reads_an_answer_and_never_who_gave_it() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    mine = await listing.mine(db, user(ASKER))
    assert [(r.cluster_id, r.state, r.match_code) for r in mine.requests] == [("synced", "pending", row.match_code)]
    assert mine.requests[0].organization_name is None, "the organization is named once it let them in"
    await requests.decline(db, user(SYNCED_RUNNER), row.id)
    mine = await listing.mine(db, user(ASKER))
    assert mine.requests[0].state == "declined" and mine.requests[0].can_ask_again_at
    assert SYNCED_RUNNER not in mine.model_dump_json()
    assert (await listing.mine(db, user(STRANGER))).requests == []


async def test_the_requester_reads_which_clusters_are_view_only() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), row.id, "view")
    mine = await listing.mine(db, user(ASKER.lower()))
    assert mine.view_only_clusters == ["lab"]
    assert mine.requests[0].organization_name is None, "looking at a cluster is no membership, so it names nobody"
    await requests.approve(db, user(RUNNER), row.id, "full")
    assert (await listing.mine(db, user(ASKER))).requests[0].organization_name


async def test_an_approval_that_no_longer_holds_reads_as_closed() -> None:
    db = await world()
    looked = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), looked.id, "view")
    await requests.remove_viewer(db, user(RUNNER), await db.scalar(select(ClusterViewer.id)))
    assert [(r.state, r.organization_name) for r in (await listing.mine(db, user(ASKER))).requests] == [("expired", None)]

    joined = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), joined.id, "full")
    assert (await listing.mine(db, user(ASKER))).requests[0].state == "approved"
    for row in (await db.execute(select(OrganizationMember).where(OrganizationMember.user_email == ASKER))).scalars():
        await db.delete(row)
    await db.commit()
    mine = (await listing.mine(db, user(ASKER))).requests
    assert [(r.state, r.organization_name) for r in mine] == [("expired", None)], "they were removed, so the page offers to ask again"


async def test_the_runner_reads_the_requests_of_their_clusters_only() -> None:
    db = await world()
    for cluster in ("lab", "synced", "alone", "shared"):
        await requests.create(db, user(ASKER), cluster)

    async def seen(who):
        return sorted(r.cluster_id for r in (await listing.to_answer(db, who)).requests)

    assert await seen(user(RUNNER)) == ["lab", "shared"]
    assert await seen(user(SYNCED_RUNNER)) == ["synced"]
    assert await seen(user(LONER)) == ["alone"]
    assert await seen(user(MEMBER)) == [] and await seen(user(ASKER)) == []
    assert await seen(admin()) == ["alone", "lab", "shared", "synced"]


async def test_the_runner_reads_what_they_may_answer() -> None:
    db = await world()
    await requests.create(db, user(ASKER), "synced")
    await requests.create(db, user(ASKER), "alone")
    mine = (await listing.to_answer(db, user(SYNCED_RUNNER))).requests[0]
    assert [(o.id, o.name, o.full_access_blocked) for o in mine.organizations] == [(SYNCED, "Synced Team", None)]
    rows = {r.cluster_id: r for r in (await listing.to_answer(db, admin())).requests}
    assert [o.full_access_blocked for o in rows["synced"].organizations] == ["needs_partner"]
    assert [o.full_access_blocked for o in rows["alone"].organizations] == ["no_organization"]


async def test_a_view_only_person_is_listed_once_as_a_viewer() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), row.id, "view")
    answer = await listing.to_answer(db, user(RUNNER))
    assert answer.requests == []
    assert [(v.user_email, v.cluster_id, v.request_id) for v in answer.viewers] == [(ASKER, "lab", row.id)]


async def test_an_inactive_organization_runs_nothing() -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    (await db.get(Organization, LOCAL)).is_active = False
    await db.commit()
    await _refused(requests.approve(db, user(RUNNER), row.id, "view"), 404, "request_not_found")
    assert (await listing.to_answer(db, admin())).requests == []
    await _refused(requests.create(db, user(STRANGER), "lab"), 409, "cluster_has_no_runner")
