"""Whoever issued a sign-in certificate was handed its key, and keeps it when their own access ends.

So the page that takes the access away also names whose certificates that person issued, and ends them
unless the caller decides otherwise. What it leaves is on the audit log either way.
"""

import json
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, text, update

from app.editions.mini import identities, issued_certificates, placement
from app.editions.mini.routers import operator_access, operators
from app.models.db_models import Organization, OrganizationMember
from app.models.mini_identity_models import LocalIdentity, LocalIdentityCertificate
from app.services import ended_access
from tests._cluster_access_world import ADMIN, LOCAL, LONER, OTHER_RUNNER, RUNNER, SECOND, STRANGER, TENANT
from tests._mini_world import active, identity, issued, mini, user, uuid_of, world  # noqa: F401

SECOND_ADMIN = "second@example.test"
A, B, C = "a" * 64, "b" * 64, "c" * 64


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch) -> List[Any]:
    seen: List[Any] = []

    async def security_event(action: str, **fields: Any) -> str:
        seen.append((action, fields.get("target_id"), fields.get("details")))
        return "evt"

    for module in (operators, operator_access, placement, issued_certificates):
        monkeypatch.setattr(module, "security_event", security_event)
    monkeypatch.setattr(ended_access, "kick", lambda _email=None: None)
    return seen


async def _listed(db: Any, email: str, by: str = ADMIN, **change: Any) -> List[tuple]:
    rows = await operator_access.list_issued_certificates(
        email=email, role=change.get("role"), organization_id=change.get("organization_id"), user=user(by), db=db)
    return sorted((row.operator_email, row.fingerprint[0]) for row in rows)


async def _change(db: Any, email: str, by: str = ADMIN, *, end: bool = True, **fields: Any) -> Any:
    return await operators.update_operator(
        uuid_of(email), operators.UpdateRequest(end_issued_certificates=end, **fields), user(by), db)


async def _revoke_from(db: Any, how: str, end: bool = True) -> None:
    if how == "delete":
        await operators.delete_operator(uuid_of(RUNNER), user(ADMIN), db, end_issued_certificates=end)
    else:
        await _change(db, RUNNER, end=end, **({"status": "revoked"} if how == "revoke" else {"role": "tenant"}))


def _summary(record: List[Any], action: str) -> Dict[str, Any]:
    [details] = [details for name, _target, details in record if name == action]
    return details


ACTIONS = {"revoke": "identity.revoke", "delete": "identity.delete", "tenant": "identity.update"}


@pytest.mark.parametrize("how", ACTIONS)
async def test_what_they_issued_to_others_ends_with_their_access(mini, record, how) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    await issued(db, LONER, RUNNER.upper(), B)
    await issued(db, TENANT, ADMIN, C)
    assert await _listed(db, RUNNER) == [(LONER, "b"), (TENANT, "a")]
    await _revoke_from(db, how)
    assert A not in await active(db, TENANT) and C in await active(db, TENANT), "somebody else holds that key"
    assert B not in await active(db, LONER)
    ended = [(target, details["fingerprint"][0], details["issued_by"]) for name, target, details in record
             if name == "identity.certificate_revoke"]
    assert sorted(ended) == [(uuid_of(LONER), "b", RUNNER), (uuid_of(TENANT), "a", RUNNER)]
    assert _summary(record, ACTIONS[how])["issued_certificates"] == {"ended": 2, "left": 0}


@pytest.mark.parametrize("how", ACTIONS)
async def test_leaving_them_active_is_a_choice_the_audit_log_keeps(mini, record, how) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    await _revoke_from(db, how, end=False)
    assert A in await active(db, TENANT)
    assert _summary(record, ACTIONS[how])["issued_certificates"] == {"ended": 0, "left": 1}


async def test_a_change_that_takes_nothing_away_says_nothing_about_certificates(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    await _change(db, RUNNER, role="admin")
    await _change(db, RUNNER, display_name="New Name")
    assert A in await active(db, TENANT)
    assert all("issued_certificates" not in details for name, _target, details in record if name == "identity.update")


async def test_a_renewal_is_theirs_too_and_their_own_certificates_are_not_in_the_list(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    await issued(db, TENANT, None, B, renewed_from=A)
    await issued(db, RUNNER, RUNNER, C)
    assert await _listed(db, RUNNER) == [(TENANT, "a"), (TENANT, "b")]


async def test_a_first_certificate_whose_audit_row_was_pruned_still_counts(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await db.execute(update(LocalIdentity).where(LocalIdentity.email == TENANT).values(issued_by=RUNNER.upper()))
    await db.commit()
    [fingerprint] = await active(db, TENANT)
    assert await _listed(db, RUNNER) == [(TENANT, fingerprint[0])]
    await issued(db, TENANT, ADMIN, C)
    assert (TENANT, "c") not in await _listed(db, RUNNER), "the log names somebody else for that one"


async def test_a_later_certificate_nobody_can_be_named_for_is_not_put_on_the_first_issuer(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await db.execute(update(LocalIdentity).where(LocalIdentity.email == TENANT).values(issued_by=RUNNER))
    await db.commit()
    await issued(db, TENANT, None, A)
    assert (TENANT, "a") not in await _listed(db, RUNNER)


async def test_a_certificate_made_on_the_host_is_not_put_on_the_first_issuer(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await db.execute(update(LocalIdentity).where(LocalIdentity.email == ADMIN).values(issued_by=SECOND_ADMIN))
    await db.execute(update(LocalIdentityCertificate).where(LocalIdentityCertificate.identity_id == (await identity(db, ADMIN)).id)
                     .values(status="revoked"))
    await db.commit()
    await issued(db, ADMIN, "host-recovery", A, action="identity.recover_admin")
    assert await _listed(db, SECOND_ADMIN) == []


@pytest.mark.parametrize("names", ["fingerprint", "address"])
async def test_a_certificate_issued_by_the_first_release_is_found(mini, record, names) -> None:  # noqa: F811
    """Its audit rows name both certificates by their fingerprint, and the upgrade knows no other issuer."""
    mini["db"] = db = await world()
    [held], [theirs] = await active(db, STRANGER), await active(db, SECOND_ADMIN)
    await db.execute(text("INSERT INTO audit_log (action, target_id, details) VALUES ('identity.issue', :t, :d)"), {
        "t": held, "d": json.dumps({"common_name": "c", "role": "partner", "issued_by": theirs if names == "fingerprint" else SECOND_ADMIN})})
    await db.commit()
    assert await _listed(db, SECOND_ADMIN) == [(STRANGER, held[0])]
    await operators.update_operator(
        "uuid-second-admin", operators.UpdateRequest(status="revoked", end_issued_certificates=True), user(ADMIN), db)
    assert await active(db, STRANGER) == set()


async def test_a_certificate_that_already_ended_or_has_nobody_behind_it_is_left_out(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    await issued(db, STRANGER, RUNNER, B)
    await operators.revoke_certificate(uuid_of(TENANT), A, user(ADMIN), db)
    await operators.delete_operator(uuid_of(STRANGER), user(ADMIN), db)
    assert await _listed(db, RUNNER) == []


# ── what a lower role could still issue stays ─────────────────────────────────────────────────

async def test_an_administrator_made_a_partner_keeps_only_what_a_partner_could_issue(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    db.add_all([OrganizationMember(organization_id=LOCAL, user_email=SECOND_ADMIN, role="partner"),
                LocalIdentity(id=60, uuid="uuid-guest", email="guest@example.test", common_name="g", role="tenant",
                              status="active", owner_org_id=LOCAL)])
    await db.commit()
    await issued(db, TENANT, SECOND_ADMIN, A)
    await issued(db, LONER, SECOND_ADMIN, B)
    await issued(db, "guest@example.test", SECOND_ADMIN, C)
    db.add(OrganizationMember(organization_id=SECOND, user_email="guest@example.test", role="tenant"))
    await db.commit()
    assert await _listed(db, SECOND_ADMIN, role="partner") == [("guest@example.test", "c"), (LONER, "b")]
    await operators.update_operator(
        "uuid-second-admin", operators.UpdateRequest(role="partner", end_issued_certificates=True), user(ADMIN), db)
    assert A in await active(db, TENANT) and B not in await active(db, LONER)
    assert C not in await active(db, "guest@example.test"), "that one also reaches an organization they do not run"


@pytest.mark.parametrize("holder", [
    {"role": "partner", "owner_org_id": LOCAL},  # A Tenant who was promoted keeps its first organization.
    {"role": "tenant", "owner_org_id": SECOND},
    {"role": "tenant", "owner_org_id": None},
])
async def test_a_partner_could_not_issue_for_everybody_it_shares_nothing_with(mini, record, holder) -> None:  # noqa: F811
    mini["db"] = db = await world()
    db.add_all([OrganizationMember(organization_id=LOCAL, user_email=SECOND_ADMIN, role="partner"),
                LocalIdentity(id=60, uuid="uuid-guest", email="guest@example.test", common_name="g", status="active", **holder)])
    await db.commit()
    await issued(db, "guest@example.test", SECOND_ADMIN, A)
    assert await _listed(db, SECOND_ADMIN, role="partner") == [("guest@example.test", "a")]


@pytest.mark.parametrize("gone", ["revoked", "sold"])
async def test_leaving_counts_what_they_can_do_now(mini, record, gone) -> None:  # noqa: F811
    """A revoked Partner can issue nothing, and whoever created an organization that was sold does not run it."""
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    if gone == "revoked":
        db.add(OrganizationMember(organization_id=SECOND, user_email=RUNNER, role="partner"))
        await db.execute(update(LocalIdentity).where(LocalIdentity.email == RUNNER).values(status="revoked"))
        await db.execute(update(LocalIdentity).where(LocalIdentity.email == TENANT).values(owner_org_id=SECOND))
        await db.execute(update(OrganizationMember).where(OrganizationMember.user_email == TENANT).values(organization_id=SECOND))
    else:
        sold = await db.get(Organization, LOCAL)
        sold.created_by, sold.source, sold.external_id = RUNNER, "orcahub", "ext-1"
    await db.commit()
    assert await _listed(db, RUNNER, organization_id=LOCAL) == [(TENANT, "a")]


async def test_the_next_request_with_an_ended_certificate_is_refused(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    assert (await identities.snapshot_by_uuid(uuid_of(TENANT))).certs[A].status == "active"
    await _change(db, RUNNER, status="revoked")
    assert (await identities.snapshot_by_uuid(uuid_of(TENANT))).certs[A].status == "revoked", "not the remembered answer"


@pytest.mark.parametrize("route", ["remove", "make-tenant"])
@pytest.mark.parametrize("end", [True, False])
async def test_who_stops_running_an_organization_loses_the_keys_of_its_tenants(mini, record, route, end) -> None:  # noqa: F811
    mini["db"] = db = await world()
    db.add(OrganizationMember(organization_id=SECOND, user_email=RUNNER, role="partner"))
    db.add(LocalIdentity(id=60, uuid="uuid-guest", email="guest@example.test", common_name="g", role="tenant",
                         status="active", owner_org_id=SECOND))
    await db.commit()
    await issued(db, TENANT, RUNNER, A)
    await issued(db, "guest@example.test", RUNNER, B)
    assert await _listed(db, RUNNER, organization_id=LOCAL) == [(TENANT, "a")]
    if route == "remove":
        await operator_access.take_member_out(LOCAL, RUNNER, end, user(ADMIN), db)
        assert (await db.execute(select(OrganizationMember.id).where(
            OrganizationMember.organization_id == LOCAL, OrganizationMember.user_email == RUNNER))).first() is None
    else:
        placed = await operator_access.place_operator(
            uuid_of(RUNNER), LOCAL, operator_access.PlaceRequest(role="tenant", end_issued_certificates=end), user(ADMIN), db)
        assert placed.certificates_ended == 0, "that number is about their own certificates"
    assert (A in await active(db, TENANT)) is not end
    assert B in await active(db, "guest@example.test"), "they still run the organization of that one"


async def test_an_administrator_who_leaves_an_organization_may_still_issue_for_anybody(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    db.add(OrganizationMember(organization_id=LOCAL, user_email=SECOND_ADMIN, role="partner"))
    await db.commit()
    await issued(db, TENANT, SECOND_ADMIN, A)
    assert await _listed(db, SECOND_ADMIN, organization_id=LOCAL) == []
    await operator_access.take_member_out(LOCAL, SECOND_ADMIN, True, user(ADMIN), db)
    assert A in await active(db, TENANT)


async def test_somebody_who_created_the_organization_runs_it_without_the_row(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    (await db.get(Organization, LOCAL)).created_by = RUNNER
    await db.commit()
    await issued(db, TENANT, RUNNER, A)
    assert await _listed(db, RUNNER, organization_id=LOCAL) == []
    await operator_access.take_member_out(LOCAL, RUNNER, True, user(ADMIN), db)
    assert A in await active(db, TENANT)


@pytest.mark.parametrize("org", [LOCAL, SECOND, 999])
async def test_nobody_to_remove_means_nothing_ends(mini, record, org) -> None:  # noqa: F811
    """A repeated click, or an organization they were never in."""
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    await operator_access.take_member_out(LOCAL, RUNNER, False, user(ADMIN), db)
    with pytest.raises(HTTPException) as refusal:
        await operator_access.take_member_out(org, RUNNER, True, user(ADMIN), db)
    assert refusal.value.status_code == 404
    await db.rollback()
    assert A in await active(db, TENANT)


async def test_removing_somebody_and_leaving_their_certificates_is_on_the_audit_log(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    await operator_access.take_member_out(LOCAL, RUNNER, False, user(ADMIN), db)
    [(target, details)] = [(target, details) for name, target, details in record if name == "identity.certificates_left"]
    assert (target, details) == (str(LOCAL), {"member": RUNNER, "issued_certificates": {"ended": 0, "left": 1}})


async def test_the_locks_of_a_removal_come_in_the_order_every_change_takes_them(mini, record, monkeypatch) -> None:  # noqa: F811
    """Holding the operators while waiting for a busy cluster would hold up every Revoke with it."""
    from app.routers import organizations
    from app.services import member_removals

    mini["db"] = db = await world()
    order: List[str] = []

    def noting(name: str, real: Any) -> Any:
        async def noted(*args: Any, **kw: Any) -> Any:
            order.append(name)
            return await real(*args, **kw)
        return noted

    guard = organizations.guard_organization_mutation

    def clusters(*args: Any, **kw: Any) -> Any:
        order.append("clusters")
        return guard(*args, **kw)

    monkeypatch.setattr(organizations, "guard_organization_mutation", clusters)
    monkeypatch.setattr(operator_access, "lock_operators", noting("operators", operator_access.lock_operators))
    monkeypatch.setattr(member_removals, "hold_rosters", noting("roster", member_removals.hold_rosters))
    await operator_access.take_member_out(LOCAL, RUNNER, True, user(ADMIN), db)
    assert order[:3] == ["clusters", "operators", "roster"]
    assert order.count("clusters") == 1, "a cluster bound meanwhile would be waited for with the operators held"


async def test_a_stranger_is_refused_before_anything_is_waited_for(mini, record, monkeypatch) -> None:  # noqa: F811
    """Otherwise the answer tells them that a cluster of that organization is being migrated."""
    from app.routers import organizations

    def guard(*_args: Any, **_kw: Any) -> Any:
        raise AssertionError("reached the cluster locks")

    mini["db"] = db = await world()
    monkeypatch.setattr(organizations, "guard_organization_mutation", guard)
    with pytest.raises(HTTPException) as refusal:
        await operator_access.take_member_out(LOCAL, TENANT, True, user(OTHER_RUNNER), db)
    assert refusal.value.status_code == 403


async def test_a_partner_who_was_just_removed_takes_nobody_out(mini, record, monkeypatch) -> None:  # noqa: F811
    """Its request passed the first check and then waited for the removal."""
    from app.services import member_removals

    mini["db"] = db = await world()
    db.add_all([OrganizationMember(organization_id=SECOND, user_email=who, role=role) for who, role in ((RUNNER, "partner"), (TENANT, "tenant"))])
    await db.commit()
    waited = member_removals.hold_rosters

    async def after_the_removal(session: Any, ids: Any) -> None:
        await session.execute(delete(OrganizationMember).where(
            OrganizationMember.organization_id == SECOND, OrganizationMember.user_email == RUNNER))
        await waited(session, ids)

    monkeypatch.setattr(member_removals, "hold_rosters", after_the_removal)
    with pytest.raises(HTTPException) as refusal:
        await operator_access.take_member_out(SECOND, TENANT, True, user(RUNNER), db)
    assert refusal.value.status_code == 403


async def test_a_refused_removal_leaves_no_trace_of_ending_anything(mini, record) -> None:  # noqa: F811
    """The audit rows go with the transaction. The log line on standard output would not."""
    mini["db"] = db = await world()
    db.add(OrganizationMember(organization_id=LOCAL, user_email=OTHER_RUNNER, role="partner"))
    (await db.get(Organization, LOCAL)).created_by = LONER
    await db.execute(update(OrganizationMember).where(OrganizationMember.user_email == RUNNER).values(role="partner"))
    await db.commit()
    await issued(db, TENANT, OTHER_RUNNER, A)
    with pytest.raises(HTTPException) as refusal:
        await operator_access.take_member_out(LOCAL, OTHER_RUNNER, True, user(RUNNER), db)
    assert refusal.value.status_code == 403 and record == []


# ── who may ask, and who must not be locked out ───────────────────────────────────────────────

async def test_a_partner_reads_nothing_about_somebody_it_does_not_work_with(mini, record) -> None:  # noqa: F811
    """An address outside its organizations would otherwise turn out to be an operator who issued here."""
    mini["db"] = db = await world()
    await issued(db, TENANT, SECOND_ADMIN, A)
    await issued(db, TENANT, OTHER_RUNNER, B)
    for change in ({}, {"role": "tenant"}, {"organization_id": LOCAL}, {"organization_id": SECOND}, {"organization_id": 999}):
        for address in (SECOND_ADMIN, OTHER_RUNNER, "nobody@example.test"):
            assert await _listed(db, address, by=RUNNER, **change) == [], (address, change)
    db.add(OrganizationMember(organization_id=LOCAL, user_email=OTHER_RUNNER, role="partner"))
    await db.commit()
    assert await _listed(db, OTHER_RUNNER, by=RUNNER, organization_id=LOCAL) == [(TENANT, "b")], "a colleague who leaves"
    assert await _listed(db, OTHER_RUNNER, by=RUNNER) == []


async def test_a_partner_is_told_what_only_an_administrator_can_end(mini, record) -> None:  # noqa: F811
    """The one who leaves could sign in as a member whom another organization manages."""
    mini["db"] = db = await world()
    (await db.get(Organization, SECOND)).created_by = OTHER_RUNNER
    db.add_all([OrganizationMember(organization_id=SECOND, user_email=who, role=role) for who, role in ((RUNNER, "partner"), (TENANT, "tenant"))])
    await db.commit()
    await issued(db, TENANT, RUNNER, A)
    await issued(db, LONER, RUNNER, B)
    rows = await operator_access.list_issued_certificates(email=RUNNER, role=None, organization_id=SECOND, user=user(OTHER_RUNNER), db=db)
    assert [(row.operator_email, row.manageable) for row in rows] == [(TENANT, False)], "and nothing about who is not in it"
    db.add(OrganizationMember(organization_id=SECOND, user_email=ADMIN, role="member"))
    await db.commit()
    await issued(db, ADMIN, RUNNER, C)
    rows = await operator_access.list_issued_certificates(email=RUNNER, role=None, organization_id=SECOND, user=user(OTHER_RUNNER), db=db)
    assert [row.operator_email for row in rows] == [TENANT], "the member list hides who the Administrator is, so this does too"
    await operator_access.take_member_out(SECOND, RUNNER, True, user(OTHER_RUNNER), db)
    assert A in await active(db, TENANT) and B in await active(db, LONER)
    assert _summary(record, "identity.certificates_left")["issued_certificates"] == {"ended": 0, "left": 3}


async def test_a_partner_cannot_look_up_who_is_in_an_organization_it_does_not_run(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    for address in (TENANT, "nobody@example.test"):
        with pytest.raises(HTTPException) as refusal:
            await operator_access.take_member_out(LOCAL, address, False, user(OTHER_RUNNER), db)
        assert (refusal.value.status_code, refusal.value.detail) == (403, "No access to this organization")
        await db.rollback()


async def test_a_partner_who_may_not_remove_somebody_ends_nothing(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    db.add(OrganizationMember(organization_id=LOCAL, user_email=LONER, role="partner"))
    await db.commit()
    await issued(db, TENANT, LONER, A)
    for by, answer in ((RUNNER, 403), (OTHER_RUNNER, 403)):
        with pytest.raises(HTTPException) as refusal:
            await operator_access.take_member_out(LOCAL, LONER, True, user(by), db)
        assert refusal.value.status_code == answer
        await db.rollback()
        assert A in await active(db, TENANT)


async def test_the_certificate_the_caller_signed_in_with_stays_and_is_pointed_out(mini, record) -> None:  # noqa: F811
    """Ending it would sign the Administrator out in the middle of the very change that needs one."""
    mini["db"] = db = await world()
    [own] = await active(db, ADMIN)
    await db.execute(update(LocalIdentity).where(LocalIdentity.email == ADMIN).values(issued_by=SECOND_ADMIN))
    await db.commit()
    await issued(db, ADMIN, SECOND_ADMIN, A)
    rows = await operator_access.list_issued_certificates(
        email=SECOND_ADMIN, role=None, organization_id=None, user=user(ADMIN), db=db)
    assert sorted((row.fingerprint, row.current) for row in rows) == sorted([(own, True), (A, False)])
    await operators.update_operator(
        "uuid-second-admin", operators.UpdateRequest(status="revoked", end_issued_certificates=True), user(ADMIN), db)
    assert await active(db, ADMIN) == {own}
    assert _summary(record, "identity.revoke")["issued_certificates"] == {"ended": 1, "left": 1}


async def test_a_kept_certificate_is_not_retired_for_a_renewal_that_was_ended(mini, record, monkeypatch) -> None:  # noqa: F811
    """The Administrator renewed, has not imported the new one, and ends what the other one issued: both are."""
    mini["db"] = db = await world()
    [own] = await active(db, ADMIN)
    await db.execute(update(LocalIdentity).where(LocalIdentity.email == ADMIN).values(issued_by=SECOND_ADMIN))
    await db.commit()
    await issued(db, ADMIN, None, B, renewed_from=own)
    await operators.update_operator(
        "uuid-second-admin", operators.UpdateRequest(status="revoked", end_issued_certificates=True), user(ADMIN), db)
    assert await active(db, ADMIN) == {own}
    await db.execute(update(LocalIdentityCertificate).values(created_at=operators.now_utc() - operators.timedelta(hours=30)))
    await db.commit()
    await identities.retire_overlapping(24)
    assert await active(db, ADMIN) == {own}, "nothing replaced it"
    again = await operators._renewable(db, uuid_of(ADMIN), SimpleNamespace(
        fingerprint=own, not_after=operators.now_utc() + operators.timedelta(days=1)), 30)
    assert again[1].fingerprint == own, "and it can be renewed again"
    monkeypatch.setattr(operators, "presented_certificate", lambda _request, _settings: SimpleNamespace(
        fingerprint=own, common_name="c", not_after=operators.now_utc() + operators.timedelta(days=1)))
    identities.forget()
    assert (await operators.my_certificate(None, user(ADMIN))).renew_available, "My Certificate offers it"


async def test_a_sign_in_that_waited_for_the_revoke_does_not_retire_the_kept_certificate(mini, record) -> None:  # noqa: F811
    """It read the renewed certificate as good, and goes on after the Revoke that ended it."""
    mini["db"] = db = await world()
    [own] = await active(db, ADMIN)
    await db.execute(update(LocalIdentity).where(LocalIdentity.email == ADMIN).values(issued_by=SECOND_ADMIN))
    await db.commit()
    await issued(db, ADMIN, None, B, renewed_from=own)
    identities.forget()
    before = await identities.snapshot_by_certificate(B)
    await operators.update_operator(
        "uuid-second-admin", operators.UpdateRequest(status="revoked", end_issued_certificates=True), user(ADMIN), db)
    await identities.record_login(before, B)
    assert await active(db, ADMIN) == {own}


async def test_the_first_sign_in_with_a_renewed_certificate_retires_the_old_one(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    [own] = await active(db, ADMIN)
    await issued(db, ADMIN, None, B, renewed_from=own)
    identities.forget()
    await identities.record_login(await identities.snapshot_by_certificate(B), B)
    assert await active(db, ADMIN) == {B}


async def test_ending_a_tenants_certificate_does_not_ask_for_an_administrator(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await issued(db, TENANT, RUNNER, A)
    yesterday = operators.now_utc() - operators.timedelta(days=1)
    for admin in (ADMIN, SECOND_ADMIN):
        await db.execute(update(LocalIdentityCertificate).where(
            LocalIdentityCertificate.identity_id == (await identity(db, admin)).id).values(not_after=yesterday))
    await db.execute(update(Organization).where(Organization.id == LOCAL).values(created_by=LONER))
    await db.commit()
    await operator_access.take_member_out(LOCAL, RUNNER, True, user(LONER), db)
    assert A not in await active(db, TENANT)


async def test_somebody_stepping_down_cannot_leave_nobody_who_signs_in(mini, record) -> None:  # noqa: F811
    """The other Administrator has only the certificate the one stepping down issued."""
    mini["db"] = db = await world()
    await db.execute(update(LocalIdentity).where(LocalIdentity.email == SECOND_ADMIN).values(issued_by=ADMIN))
    await db.commit()
    with pytest.raises(HTTPException) as refusal:
        await _change(db, ADMIN, role="partner")
    assert refusal.value.status_code == 409 and "Administrator" in refusal.value.detail
    await db.rollback()
    assert await active(db, SECOND_ADMIN) == {"f" * 64} and (await identity(db, ADMIN)).role == "admin"
    await _change(db, ADMIN, role="partner", end=False)
    assert (await identity(db, ADMIN)).role == "partner"
