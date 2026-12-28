"""Who may put an operator in an organization, and as what.

Whoever runs an organization decides about its clusters, so a Partner may add only Tenants it already
manages, and an operator whose own role is Tenant never runs one.
"""

from typing import Any, Dict, List

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update

from app.editions.mini import placement
from app.editions.mini.routers import operator_access
from app.models.access_ending_models import AccessEnding
from app.models.db_models import Organization, OrganizationMember
from app.models.mini_identity_models import LocalIdentity
from app.routers import organizations
from app.services import ended_access
from tests._cluster_access_world import ADMIN, ASKER, LOCAL, LONER, OTHER_RUNNER, RUNNER, SECOND, TENANT
from tests._mini_world import active, identity, issued, mini, user, uuid_of, world  # noqa: F401


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch) -> Dict[str, List[Any]]:
    seen: Dict[str, List[Any]] = {"events": [], "kicked": []}

    async def security_event(action: str, **fields: Any) -> str:
        seen["events"].append((action, fields.get("organization_id"), fields.get("details")))
        return "evt"

    monkeypatch.setattr(operator_access, "security_event", security_event)
    monkeypatch.setattr(placement, "security_event", security_event)
    monkeypatch.setattr(ended_access, "kick", lambda email=None: seen["kicked"].append(email))
    return seen


async def _place(db: Any, email: str, org: int, role: str, by: str) -> Any:
    return await operator_access.place_operator(uuid_of(email), org, operator_access.PlaceRequest(role=role), user(by), db)


async def _role_in(db: Any, email: str, org: int) -> List[str]:
    return (await db.execute(select(OrganizationMember.role).where(
        OrganizationMember.user_email == email.lower(), OrganizationMember.organization_id == org))).scalars().all()


@pytest.mark.parametrize("role", ["partner", "tenant"])
async def test_an_administrator_places_a_partner_in_either_role(mini, record, role) -> None:  # noqa: F811
    mini["db"] = db = await world()
    placed = await _place(db, LONER, LOCAL, role, ADMIN)
    assert (placed.user_email, placed.organization_id, placed.role) == (LONER, LOCAL, role)
    assert await _role_in(db, LONER, LOCAL) == [role]
    assert record["events"] == [("organization.member.add", LOCAL, {"member": LONER, "role": role})]


async def test_asking_twice_leaves_one_row_and_one_record(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    for _ in range(2):
        await _place(db, LONER, LOCAL, "partner", ADMIN)
    assert await _role_in(db, LONER, LOCAL) == ["partner"] and len(record["events"]) == 1


async def test_a_tenant_never_runs_an_organization(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    with pytest.raises(HTTPException) as refused:
        await _place(db, TENANT, LOCAL, "partner", ADMIN)
    assert refused.value.status_code == 409 and "Partner" in refused.value.detail
    assert await _role_in(db, TENANT, LOCAL) == ["tenant"] and record["events"] == []


async def test_a_partner_adds_only_a_tenant_it_manages_to_an_organization_it_runs(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    db.add(OrganizationMember(organization_id=SECOND, user_email=RUNNER, role="partner"))
    await db.commit()
    assert (await _place(db, TENANT, SECOND, "tenant", RUNNER)).role == "tenant"
    for email, org, role, by, code in (
        (TENANT, SECOND, "partner", RUNNER, 403),       # may not make partners
        (LONER, LOCAL, "tenant", RUNNER, 404),          # not an operator it manages
        (ADMIN, LOCAL, "tenant", RUNNER, 404),          # an Administrator is out of its sight
        (TENANT, SECOND, "tenant", OTHER_RUNNER, 404),  # somebody else's Tenant
    ):
        with pytest.raises(HTTPException) as refused:
            await _place(db, email, org, role, by)
        assert refused.value.status_code == code, (email, org, role, by)


async def test_a_partner_reaches_no_organization_it_does_not_run(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    with pytest.raises(HTTPException) as refused:
        await _place(db, TENANT, SECOND, "tenant", RUNNER)
    assert refused.value.status_code == 403 and await _role_in(db, TENANT, SECOND) == []


async def test_a_partner_row_is_not_a_partners_to_lower(mini, record) -> None:  # noqa: F811
    """A Tenant can still hold a partner row from the time its role was Partner."""
    mini["db"] = db = await world()
    row = (await db.execute(select(OrganizationMember).where(OrganizationMember.user_email == TENANT))).scalar_one()
    row.role = "partner"
    await db.commit()
    with pytest.raises(HTTPException) as refused:
        await _place(db, TENANT, LOCAL, "tenant", RUNNER)
    assert refused.value.status_code == 403
    assert (await _place(db, TENANT, LOCAL, "tenant", ADMIN)).role == "tenant"


async def test_no_longer_running_an_organization_ends_what_was_made_there(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _place(db, RUNNER, LOCAL, "tenant", ADMIN)
    rows = (await db.execute(select(AccessEnding.user_email, AccessEnding.organization_id, AccessEnding.cluster_id))).all()
    assert {tuple(row)[:2] for row in rows} == {(RUNNER, LOCAL)} and {"lab", "shared"} <= {row.cluster_id for row in rows}
    assert record["events"] == [
        ("organization.member.role", LOCAL, {"member": RUNNER, "role": "tenant", "previous_role": "partner"})
    ]
    assert record["kicked"] == [None]


@pytest.mark.parametrize("how, code", [("missing", 404), ("inactive", 409), ("deleted", 409)])
async def test_what_is_gone_takes_nobody_in(mini, record, how, code) -> None:  # noqa: F811
    mini["db"] = db = await world()
    org = LOCAL
    if how == "missing":
        org = 999
    elif how == "inactive":
        (await db.get(Organization, LOCAL)).is_active = False
    else:
        (await identity(db, ASKER)).status = "deleted"
    await db.commit()
    with pytest.raises(HTTPException) as refused:
        await _place(db, ASKER, org, "partner", ADMIN)
    assert refused.value.status_code == code and record["events"] == []


async def test_whoever_created_an_organization_is_not_made_less_there(mini, record) -> None:  # noqa: F811
    """It would answer "done" and change nothing: they run it whatever their row says."""
    mini["db"] = db = await world()
    (await db.get(Organization, LOCAL)).created_by = LONER.upper()
    await db.commit()
    with pytest.raises(HTTPException) as refused:
        await _place(db, LONER, LOCAL, "tenant", ADMIN)
    assert refused.value.status_code == 409 and "created" in refused.value.detail
    assert await _role_in(db, LONER, LOCAL) == [] and record["events"] == []


async def test_an_address_in_two_spellings_changes_everywhere(mini, record) -> None:  # noqa: F811
    """Whoever runs an organization is found in any spelling, so one row left behind keeps them running it."""
    mini["db"] = db = await world()
    db.add(OrganizationMember(organization_id=LOCAL, user_email=RUNNER.upper(), role="partner"))
    await db.commit()
    await _place(db, RUNNER, LOCAL, "tenant", ADMIN)
    rows = (await db.execute(select(OrganizationMember.user_email, OrganizationMember.role).where(
        OrganizationMember.organization_id == LOCAL, OrganizationMember.user_email.in_([RUNNER, RUNNER.upper()])))).all()
    assert sorted(tuple(row) for row in rows) == [(RUNNER.upper(), "tenant"), (RUNNER, "tenant")]
    assert (await db.execute(select(AccessEnding.id))).first() is not None


async def test_an_address_in_another_spelling_becomes_the_one_they_sign_in_with(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    db.add(OrganizationMember(organization_id=LOCAL, user_email=LONER.upper(), role="tenant"))
    await db.commit()
    await _place(db, LONER, LOCAL, "tenant", ADMIN)
    addresses = (await db.execute(select(OrganizationMember.user_email).where(OrganizationMember.organization_id == LOCAL))).scalars()
    assert [address for address in addresses if address.lower() == LONER] == [LONER]


# ---------------------------------------------------------------------------
# A certificate somebody else holds the key of
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("issuer, stays", [
    (RUNNER, False),        # runs LOCAL only, and would reach SECOND by signing in as this Tenant
    (None, False),          # nobody can say who holds it
    (ADMIN, True),          # reaches everything anyway
    (OTHER_RUNNER, True),   # runs SECOND itself
    (TENANT, True),         # renewed by the Tenant from one that was theirs
])
async def test_a_certificate_stays_only_with_an_issuer_who_reaches_the_organization_anyway(
    mini, record, issuer, stays,  # noqa: F811
) -> None:
    mini["db"] = db = await world()
    await _forget_the_first(db)
    await issued(db, TENANT, issuer, "a" * 64)
    placed = await _place(db, TENANT, SECOND, "tenant", ADMIN)
    assert await active(db, TENANT) == ({"a" * 64} if stays else set())
    assert placed.certificates_ended == (0 if stays else 1)
    ended = [details for action, _org, details in record["events"] if action == "identity.certificate_revoke"]
    assert ended == ([] if stays else [{"email": TENANT, "fingerprint": "a" * 64, "joins_organization": SECOND}])


async def _forget_the_first(db: Any) -> None:
    from app.models.mini_identity_models import LocalIdentityCertificate
    from sqlalchemy import update

    await db.execute(update(LocalIdentityCertificate).where(
        LocalIdentityCertificate.identity_id == (await identity(db, TENANT)).id).values(status="superseded"))
    await db.commit()


async def test_a_renewal_belongs_to_whoever_issued_the_first_one(mini, record) -> None:  # noqa: F811
    """The issuer holds that key, so the issuer could have renewed it and kept the new one."""
    mini["db"] = db = await world()
    await _forget_the_first(db)
    await issued(db, TENANT, RUNNER, "a" * 64)
    await issued(db, TENANT, None, "b" * 64, renewed_from="a" * 64)
    await issued(db, TENANT, None, "c" * 64, renewed_from="b" * 64)
    await issued(db, TENANT, ADMIN, "d" * 64)
    assert (await _place(db, TENANT, SECOND, "tenant", ADMIN)).certificates_ended == 3
    assert await active(db, TENANT) == {"d" * 64}


async def test_a_renewal_of_a_certificate_an_administrator_issued_stays(mini, record) -> None:  # noqa: F811
    """No audit row names an issuer of a renewal, so it has to be found through the first one."""
    mini["db"] = db = await world()
    await _forget_the_first(db)
    await issued(db, TENANT, ADMIN, "a" * 64)
    await issued(db, TENANT, None, "b" * 64, renewed_from="a" * 64)
    assert (await _place(db, TENANT, SECOND, "tenant", ADMIN)).certificates_ended == 0
    assert await active(db, TENANT) == {"a" * 64, "b" * 64}


async def test_adding_somebody_who_is_already_there_records_no_ended_certificate(mini, record) -> None:  # noqa: F811
    """The shared route refuses it afterwards, and a log line written by then cannot be taken back."""
    mini["db"] = db = await world()
    await issued(db, TENANT, OTHER_RUNNER, "a" * 64)
    before = await active(db, TENANT)
    assert await _add(db, TENANT, LOCAL, ADMIN) in (400, 409)
    assert record["events"] == [] and await active(db, TENANT) == before


@pytest.mark.parametrize("change", ["demoted", "revoked"])
async def test_an_issuer_who_is_no_administrator_any_more_does_not_come_along(mini, record, change) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _forget_the_first(db)
    await issued(db, TENANT, "second@example.test", "a" * 64)
    second = await identity(db, "second@example.test")
    second.role, second.status = ("partner", "active") if change == "demoted" else ("admin", "revoked")
    await db.commit()
    assert (await _place(db, TENANT, SECOND, "tenant", ADMIN)).certificates_ended == 1


@pytest.mark.parametrize("route", ["place", "shared"])
@pytest.mark.parametrize("change", [{"status": "revoked"}, {"role": "tenant"}])
async def test_an_issuer_who_lost_the_role_does_not_come_along_on_an_old_row(mini, record, change, route) -> None:  # noqa: F811
    """Their row in the organization stays when they are revoked, and gives them nothing."""
    mini["db"] = db = await world()
    await _forget_the_first(db)
    await issued(db, TENANT, RUNNER, "a" * 64)
    db.add(OrganizationMember(organization_id=SECOND, user_email=RUNNER, role="partner"))
    await db.commit()
    await db.execute(update(LocalIdentity).where(LocalIdentity.email == RUNNER).values(**change))
    await db.commit()
    if route == "place":
        assert (await _place(db, TENANT, SECOND, "tenant", ADMIN)).certificates_ended == 1
    else:
        assert await _add(db, TENANT, SECOND, ADMIN) == 200
    assert await active(db, TENANT) == set()


@pytest.mark.parametrize("route", ["place", "shared"])
async def test_a_row_in_another_spelling_gave_nothing_so_the_certificates_are_still_checked(mini, record, route) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _forget_the_first(db)
    await issued(db, TENANT, RUNNER, "a" * 64)
    db.add(OrganizationMember(organization_id=SECOND, user_email=TENANT.upper(), role="tenant"))
    await db.commit()
    if route == "place":
        assert (await _place(db, TENANT, SECOND, "tenant", ADMIN)).certificates_ended == 1
        assert await active(db, TENANT) == set()
    else:
        answered = await _add(db, TENANT, SECOND, ADMIN)
        reaches = TENANT in (await db.execute(select(OrganizationMember.user_email).where(
            OrganizationMember.organization_id == SECOND))).scalars().all()
        assert (await active(db, TENANT) == set()) if reaches else answered in (400, 409)


async def test_a_change_inside_the_organization_ends_no_certificate(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await issued(db, TENANT, OTHER_RUNNER, "a" * 64)
    before = await active(db, TENANT)
    assert (await _place(db, TENANT, LOCAL, "tenant", ADMIN)).certificates_ended == 0
    assert await active(db, TENANT) == before


async def test_a_partner_who_runs_both_moves_its_own_tenant_without_a_new_certificate(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _forget_the_first(db)
    await issued(db, TENANT, RUNNER, "a" * 64)
    db.add(OrganizationMember(organization_id=SECOND, user_email=RUNNER, role="partner"))
    await db.commit()
    assert (await _place(db, TENANT, SECOND, "tenant", RUNNER)).certificates_ended == 0
    assert await active(db, TENANT) == {"a" * 64}


# ---------------------------------------------------------------------------
# The shared "add a member" route, which takes any address
# ---------------------------------------------------------------------------


async def _add(db: Any, address: str, org: int, by: str) -> int:
    try:
        await organizations.add_member(org, organizations.MemberAddRequest(user_email=address), user(by), db)
    except HTTPException as exc:
        await db.rollback()
        return exc.status_code
    return 200


async def test_a_partner_who_was_just_removed_adds_nobody(mini, record, monkeypatch) -> None:  # noqa: F811
    """Its request waited for the removal, which the check before the wait could not see."""
    mini["db"] = db = await world()
    db.add(OrganizationMember(organization_id=SECOND, user_email=RUNNER, role="partner"))
    await db.commit()
    waited = placement.hold_rosters

    async def after_the_removal(session: Any, ids: Any) -> None:
        await session.execute(delete(OrganizationMember).where(
            OrganizationMember.organization_id == SECOND, OrganizationMember.user_email == RUNNER))
        await waited(session, ids)

    monkeypatch.setattr(placement, "hold_rosters", after_the_removal)
    assert await _add(db, TENANT, SECOND, RUNNER) == 403


@pytest.mark.parametrize("address", [LONER, ADMIN, "nobody@example.test"])
async def test_a_partner_adds_nobody_it_does_not_manage(mini, record, address) -> None:  # noqa: F811
    """The same answer for an operator and for an address nobody signs in with."""
    mini["db"] = db = await world()
    assert await _add(db, address, LOCAL, RUNNER) == 404
    assert await _role_in(db, address, LOCAL) == []


async def test_a_partner_adds_its_own_tenant_and_an_administrator_adds_anybody(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    db.add(OrganizationMember(organization_id=SECOND, user_email=RUNNER, role="partner"))
    await db.commit()
    assert await _add(db, TENANT, SECOND, RUNNER) == 200
    assert await _add(db, LONER, LOCAL, ADMIN) == 200
    assert await _add(db, "somebody@example.test", LOCAL, ADMIN) == 200


async def test_the_shared_route_ends_the_same_certificates(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _forget_the_first(db)
    await issued(db, TENANT, RUNNER, "a" * 64)
    assert await _add(db, TENANT, SECOND, ADMIN) == 200
    assert await active(db, TENANT) == set()


async def test_the_shared_route_takes_no_second_spelling_and_nobody_deleted(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    assert await _add(db, LONER.upper(), LOCAL, ADMIN) == 422
    (await identity(db, LONER)).status = "deleted"
    await db.commit()
    assert await _add(db, LONER, LOCAL, ADMIN) == 409


# ---------------------------------------------------------------------------
# The list the page works from
# ---------------------------------------------------------------------------


async def _list(db: Any, by: str) -> Dict[int, Any]:
    return {org.id: org for org in await operator_access.list_operator_organizations(user(by), db)}


async def test_an_administrator_sees_every_organization_with_its_people_and_clusters(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    orgs = await _list(db, ADMIN)
    assert set(orgs) == {LOCAL, 2, SECOND} and all(org.manageable for org in orgs.values())
    assert "system" not in {row.user_email for row in orgs[2].members}, "a synced organization has no person who created it"
    people = {row.user_email: row for row in orgs[LOCAL].members}
    assert (people[RUNNER].role, people[RUNNER].operator_uuid, people[RUNNER].operator_role) == ("partner", uuid_of(RUNNER), "partner")
    assert (people[TENANT].role, people[TENANT].operator_role) == ("tenant", "tenant")
    unknown = people["member@example.test"]
    assert (unknown.role, unknown.operator_uuid, unknown.operator_status) == ("tenant", None, None)
    assert [address for address, row in people.items() if not row.removable] == ["x@example.test"], "whoever created it"
    assert {(c.cluster_id, c.kind) for c in orgs[LOCAL].clusters} == {("lab", "registered"), ("shared", "registered")}


async def test_a_partner_sees_only_its_own_and_may_not_remove_another_partner(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _place(db, LONER, LOCAL, "partner", ADMIN)
    db.add(OrganizationMember(organization_id=SECOND, user_email=RUNNER, role="tenant"))
    await db.commit()
    orgs = await _list(db, RUNNER)
    assert {org.id: org.manageable for org in orgs.values()} == {LOCAL: True, SECOND: False}
    removable = {row.user_email: row.removable for row in orgs[LOCAL].members}
    assert removable == {RUNNER: True, LONER: False, TENANT: True, "member@example.test": True, "x@example.test": False}
    assert not any(row.removable for row in orgs[SECOND].members)


@pytest.mark.parametrize("creator", [LONER, "nobody@example.test"])
async def test_a_partner_cannot_tell_from_the_list_whether_a_creator_signs_in(mini, record, creator) -> None:  # noqa: F811
    mini["db"] = db = await world()
    (await db.get(Organization, LOCAL)).created_by = creator
    await db.commit()
    row = next(row for row in (await _list(db, RUNNER))[LOCAL].members if row.creator)
    assert (row.user_email, row.operator_uuid, row.operator_role, row.operator_hidden) == (creator, None, None, True)


async def test_whoever_created_an_organization_is_shown_running_it(mini, record) -> None:  # noqa: F811
    """Their row says "member", and they run it whatever it says."""
    mini["db"] = db = await world()
    (await db.get(Organization, LOCAL)).created_by = LONER
    db.add(OrganizationMember(organization_id=LOCAL, user_email=LONER, role="member"))
    await db.commit()
    row = next(row for row in (await _list(db, ADMIN))[LOCAL].members if row.user_email == LONER)
    assert (row.role, row.creator) == ("partner", True)


async def test_a_creator_without_a_row_is_shown_because_they_still_run_it(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    (await db.get(Organization, LOCAL)).created_by = LONER
    await db.commit()
    row = next(row for row in (await _list(db, ADMIN))[LOCAL].members if row.user_email == LONER)
    assert (row.role, row.creator, row.removable) == ("partner", True, False)


async def test_a_partner_reads_nothing_about_an_operator_it_does_not_manage(mini, record) -> None:  # noqa: F811
    """Belonging together is no reason: an Administrator or an older release may have added any address."""
    mini["db"] = db = await world()
    db.add_all([OrganizationMember(organization_id=LOCAL, user_email=ADMIN, role="member"),
                OrganizationMember(organization_id=LOCAL, user_email=LONER, role="partner")])
    await db.commit()
    people = {row.user_email: row for row in (await _list(db, RUNNER))[LOCAL].members}
    for hidden in (ADMIN, LONER, "member@example.test"):
        row = people[hidden]
        assert row.operator_hidden, hidden
        assert (row.display_name, row.operator_uuid, row.operator_role, row.operator_status) == (None,) * 4
    assert people[TENANT].operator_role == "tenant" and people[RUNNER].operator_role == "partner"
    assert not people[TENANT].operator_hidden and not people[RUNNER].operator_hidden
    assert not any(row.operator_hidden for row in (await _list(db, ADMIN))[LOCAL].members)


async def test_a_partner_reads_a_tenant_an_administrator_put_in_its_organization(mini, record) -> None:  # noqa: F811
    """It decides what that Tenant reaches there, so it has to see that it is one."""
    mini["db"] = db = await world()
    await _place(db, TENANT, SECOND, "tenant", ADMIN)
    row = next(row for row in (await _list(db, OTHER_RUNNER))[SECOND].members if row.user_email == TENANT)
    assert (row.operator_role, row.operator_status, row.operator_hidden) == ("tenant", "active", False)


async def test_a_partner_who_only_belongs_reads_nothing_about_the_others(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _place(db, LONER, LOCAL, "tenant", ADMIN)
    people = {row.user_email: row for row in (await _list(db, LONER))[LOCAL].members}
    assert people[TENANT].operator_hidden and people[RUNNER].operator_hidden and not people[LONER].operator_hidden
