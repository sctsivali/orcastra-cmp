"""A person removed here stays removed while OrcaHub has not heard of it.

OrcaHub sends its member list again every few minutes. A removal it did not receive used to be undone by
the next list. It is stored with the removal, sent until OrcaHub answers, and holds that person out of
every list and purchase meanwhile. When OrcaHub refuses it for good, OrcaHub's list wins again.
"""

import json
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, Dict, List, Optional

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.core.auth import AuthenticatedUser
from app.models.db_models import Organization, OrganizationMember, OrganizationOwnerKey
from app.models.member_removal_models import REFUSED, TAKEN, WAITING, MemberRemoval
from app.routers import integrations, organizations, user_groups
from app.services import authentik_sync, member_removals
from app.services.cluster_access.common import aware, now
from app.services.integration_roles import ROLE_TENANT
from app.services.orcahub_sync import MemberPush
from tests._sqlite_session import org_tables, sqlite_session
from tests.test_a_member_push_names_its_organization import Hub, hub  # noqa: F401
from tests.test_a_member_push_needs_an_org_this_key_claimed import KEY, _member, _sync
from tests.test_an_integration_key_never_demotes import FakeAuthentik

WHO, STAYS, RUNNER = "Person@example.com", "stays@example.test", "runner@example.test"
REMOVED = {"data": {"synced": 0, "removed": 1}}
REFUSED_BY_RULE = {"data": {"synced": 0, "removed": 0, "errors": [f"{WHO}: Only platform admins can remove Partners"]}}
FAILURES = [500, 503, 403, b"not json", RuntimeError("down")]


def user(email: str, group: str = "role_partner") -> AuthenticatedUser:
    return AuthenticatedUser(user_id=email, email=email, groups=[group], raw_claims={"sub": email, "email": email})


ADMIN = user("ops@example.test", "role_admin")


@pytest.fixture
def authentik(monkeypatch: pytest.MonkeyPatch) -> Any:
    class Authentik(FakeAuthentik):
        confirms = True

        async def remove_user_from_all_roles(self, _email: str) -> bool:
            return self.confirms

        async def sync_user_role(self, email: str, role: str) -> bool:
            self.changes.append((email, role))
            return True

    service = Authentik({ROLE_TENANT})
    monkeypatch.setattr(authentik_sync, "get_authentik_sync", lambda: service)
    monkeypatch.setattr(user_groups, "get_authentik_sync", lambda: service)
    return service


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    monkeypatch.setattr(member_removals.activity_logger, "log_activity", lambda **kw: rows.append(kw))
    return rows


@pytest.fixture(autouse=True)
def unfenced(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def _fence(_db: Any, *, organization_id: int) -> Any:
        yield

    monkeypatch.setattr(organizations, "guard_organization_mutation", _fence)


async def _world() -> Any:
    """`Legacy` and `Second` are managed by OrcaHub, `Local` is not. The person is in all three."""
    db = sqlite_session(*org_tables())
    db.add_all([
        Organization(id=1, name="Legacy", slug="legacy", source="orcahub", external_id="ext-legacy",
                     api_key_id=KEY, created_by="system", is_active=True),
        Organization(id=2, name="Second", slug="second", source="orcahub", external_id="ext-second",
                     api_key_id="oak_second", created_by="system", is_active=True),
        Organization(id=3, name="Local", slug="local", source="local", created_by=RUNNER, is_active=True),
    ])
    await db.commit()
    db.add_all([
        OrganizationMember(organization_id=org, user_email=WHO, role="tenant", invited_by="orcahub-sync")
        for org in (1, 2, 3)
    ])
    db.add_all([
        OrganizationMember(organization_id=1, user_email=STAYS, role="tenant", invited_by="orcahub-sync"),
        OrganizationMember(organization_id=1, user_email=RUNNER, role="partner", invited_by="orcahub-sync"),
    ])
    await db.commit()
    return db


async def _rows(db: Any) -> List[tuple]:
    """What still waits for OrcaHub, or was refused by it."""
    return sorted((await db.execute(
        select(MemberRemoval.organization_id, MemberRemoval.user_email, MemberRemoval.state)
        .where(MemberRemoval.state != TAKEN)
    )).tuples().all())


async def _later(db: Any, minutes: int = 2) -> None:
    """OrcaHub took the removals a while ago."""
    for row in (await db.execute(select(MemberRemoval).where(MemberRemoval.state == TAKEN))).scalars():
        row.settled_at -= timedelta(minutes=minutes)
    await db.commit()


async def _is_in(db: Any, org_id: int, email: str = WHO) -> bool:
    return bool(await db.scalar(select(OrganizationMember.id).where(
        OrganizationMember.organization_id == org_id, func.lower(OrganizationMember.user_email) == email.lower(),
    )))


def _maker(db: Any) -> Any:
    @asynccontextmanager
    async def session() -> Any:
        yield db

    return session


async def _due(db: Any) -> None:
    for row in (await db.execute(select(MemberRemoval))).scalars():
        row.next_attempt_at = now() - timedelta(seconds=1)
    await db.commit()


async def _sweep(db: Any) -> int:
    await _due(db)
    return await member_removals.sweep(_maker(db))


async def _remove(db: Any, caller: AuthenticatedUser = ADMIN, email: str = WHO) -> Dict[str, Any]:
    return await user_groups.remove_user_from_all(email, user=caller, db=db)


def _down(hub: Hub, answer: Any = 503) -> None:  # noqa: F811
    hub.by_key.update({KEY: answer, "oak_second": answer})


# ── while OrcaHub has not taken it ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("answer", FAILURES, ids=["500", "503", "403", "unreadable", "unreachable"])
async def test_a_list_from_orcahub_does_not_bring_them_back(hub: Hub, authentik: Any, audits: Any, answer: Any) -> None:  # noqa: F811
    _down(hub, answer)
    db = await _world()
    reply = await _remove(db)
    assert reply["orcahub_note"] == member_removals.NOT_TAKEN_YET
    assert await _rows(db) == [(1, WHO, WAITING), (2, WHO, WAITING)], "the local organization has nobody to tell"

    authentik.changes.clear()
    result = await _sync(db, [_member(WHO.lower()), _member(STAYS), _member("new@example.test")])
    assert result.members_synced == 2
    assert not await _is_in(db, 1) and await _is_in(db, 1, STAYS) and await _is_in(db, 1, "new@example.test")
    assert not [change for change in authentik.changes if WHO.lower() in str(change).lower()], "no role comes back either"


async def test_the_answer_counts_who_was_left_out_on_purpose(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    """OrcaHub compares the counts with what it sent, and pauses its lists when somebody is missing."""
    _down(hub)
    db = await _world()
    people = [_member(WHO.lower()), _member(STAYS), _member("new@example.test")]
    whole = await _sync(db, people)
    assert (whole.members_synced, whole.members_held) == (3, 0)

    await _remove(db)
    waiting = await _sync(db, people)
    assert (waiting.members_synced, waiting.members_held) == (2, 1)

    _down(hub, REMOVED)
    await _sweep(db)
    just_taken = await _sync(db, people)
    assert (just_taken.members_synced, just_taken.members_held) == (2, 1), "this list may be older than the removal"

    await _later(db)
    invited_again = await _sync(db, people)
    assert (invited_again.members_synced, invited_again.members_held) == (3, 0)


async def test_nobody_is_held_once_orcahub_refused_for_good(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub, REFUSED_BY_RULE)
    db = await _world()
    await _remove(db)
    during = await _sync(db, [_member(WHO)])
    assert (during.members_synced, during.members_held) == (0, 1)
    for _ in range(member_removals.REFUSALS_THAT_COUNT - 1):
        await _sweep(db)
    after = await _sync(db, [_member(WHO)])
    assert (after.members_synced, after.members_held) == (1, 0)


async def test_what_really_failed_is_not_counted_as_held(
    hub: Hub, authentik: Any, audits: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Otherwise OrcaHub would take a list that did not arrive for a complete one."""
    _down(hub)
    db = await _world()
    await _remove(db)
    real = integrations.stored_member_role

    def _broken(role: str) -> str:
        if role == "PARTNER":
            raise RuntimeError("the row could not be written")
        return real(role)

    monkeypatch.setattr(integrations, "stored_member_role", _broken)
    result = await _sync(db, [
        _member("broken@example.test", "PARTNER"),
        _member(WHO, org="ext-unknown"),
        _member(WHO, org="ext-second"),
        _member(WHO, action="remove"),
        _member(STAYS),
    ])
    assert (result.members_synced, result.members_held) == (1, 0), "another key's organization is not ours to answer for"


async def test_the_next_answer_settles_it_and_then_the_list_decides(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub)
    db = await _world()
    await _remove(db)
    _down(hub, REMOVED)
    hub.sent.clear()
    assert await _sweep(db) == 2
    assert sorted(hub.organizations) == ["ext-legacy", "ext-second"]
    assert all(body["members"] == [{"email": WHO, "name": None, "role": "tenant", "action": "remove"}]
               for _key, _url, body in hub.sent)
    assert await _rows(db) == []
    delivered = [row for row in audits if row["action"] == "organization.member.remove_delivered"]
    assert {row["target_organization_id"] for row in delivered} == {1, 2}
    assert all(row["system"] and row["result"] == "success" for row in delivered)

    await _sync(db, [_member(WHO)])
    assert not await _is_in(db, 1), "OrcaHub wrote this list before it took the removal"
    await _later(db)
    await _sync(db, [_member(WHO)])
    assert await _is_in(db, 1), "invited again in OrcaHub afterwards"


async def test_a_removal_orcahub_takes_at_once_leaves_nothing_waiting(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub, REMOVED)
    db = await _world()
    assert (await _remove(db))["orcahub_note"] is None
    assert await _rows(db) == []
    removed = [row for row in audits if row["action"] == "organization.member.remove"]
    assert [row["target_organization_id"] for row in removed] == [1, 2, 3], "the local one is on record too"


async def test_a_list_that_was_running_when_orcahub_took_it_does_not_bring_them_back(
    hub: Hub, authentik: Any, audits: Any, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """A list is worked off member by member, so the removal can start and finish in the middle of it."""
    _down(hub, REMOVED)
    db = await _world()
    real, started = integrations.apply_upsert_role, []

    async def _slow(*args: Any) -> None:
        if not started:
            started.append(True)
            assert (await _remove(db))["orcahub_note"] is None
            await _later(db, minutes=0)
        await real(*args)

    monkeypatch.setattr(integrations, "apply_upsert_role", _slow)
    await _sync(db, [_member(STAYS), _member(WHO)])
    assert started and not await _is_in(db, 1)


async def test_a_platform_admin_there_is_not_removed_and_somebody_is_told(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    """OrcaHub answers and changes nothing, so this is no removal it took."""
    _down(hub, {"data": {"synced": 0, "removed": 0, "skippedAdmins": [WHO]}})
    db = await _world()
    assert "platform admin" in (await _remove(db))["orcahub_note"]
    assert await _rows(db) == [(1, WHO, WAITING), (2, WHO, WAITING)]
    assert not [row for row in audits if row["action"] == "organization.member.remove_delivered"]


async def test_lists_do_not_use_up_the_refusals(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    """A short fault in OrcaHub looks like a refusal, and it may send a list for every edit meanwhile."""
    _down(hub, REFUSED_BY_RULE)
    db = await _world()
    await _remove(db)
    for _ in range(member_removals.REFUSALS_THAT_COUNT + 1):
        await _sync(db, [_member(WHO)])
        assert await member_removals.sweep(_maker(db)) == 0
    assert await _rows(db) == [(1, WHO, WAITING), (2, WHO, WAITING)]


async def test_a_key_that_could_not_be_read_is_not_a_refusal(
    hub: Hub, authentik: Any, audits: Any  # noqa: F811
) -> None:
    hub.by_key.update({KEY: 409, "oak_second": REMOVED})
    db = await _world()
    db.add(OrganizationOwnerKey(organization_id=1, api_key_id="oak_dead_unreadable", added_by="x", added_via="backfill"))
    await db.commit()
    assert (await _remove(db))["orcahub_note"] == member_removals.NOT_TAKEN_YET
    row = (await db.execute(select(MemberRemoval).where(MemberRemoval.organization_id == 1))).scalar_one()
    assert (row.state, row.refusals) == (WAITING, 0)


async def test_they_were_never_there_is_an_answer(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub, {"data": {"synced": 0, "removed": 0}})
    db = await _world()
    assert (await _remove(db))["orcahub_note"] is None and await _rows(db) == []


async def test_an_organization_disconnected_meanwhile_has_nothing_left_to_tell(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub)
    db = await _world()
    await _remove(db)
    (await db.get(Organization, 1)).api_key_id = None
    await db.commit()
    hub.sent.clear()
    await _sweep(db)
    assert await _rows(db) == [(2, WHO, WAITING)] and hub.organizations == ["ext-second"]


async def test_only_the_organization_that_failed_waits(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    hub.by_key.update({KEY: 503, "oak_second": REMOVED})
    db = await _world()
    assert (await _remove(db))["orcahub_note"] == member_removals.NOT_TAKEN_YET
    assert await _rows(db) == [(1, WHO, WAITING)]


async def test_the_pause_grows_and_a_call_from_orcahub_ends_it(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub)
    db = await _world()
    await _remove(db)
    pauses = []
    for _ in range(8):
        await _sweep(db)
        row = (await db.execute(select(MemberRemoval).where(MemberRemoval.organization_id == 1))).scalar_one()
        pauses.append(round((row.next_attempt_at.replace(tzinfo=now().tzinfo) - now()).total_seconds()))
    assert pauses == sorted(pauses) and pauses[-1] == 1800, "it never gives up"
    assert await member_removals.sweep(_maker(db)) == 0, "nothing is due"
    await _sync(db, [_member(WHO)])
    assert await member_removals.sweep(_maker(db)) == 1, "OrcaHub is up again, so it is told now"


async def test_a_removal_whose_request_ended_early_is_still_sent(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    """An Administrator's removal is saved before the identity provider is asked, which may fail."""
    authentik.confirms = False
    db = await _world()
    with pytest.raises(HTTPException) as failed:
        await _remove(db)
    assert failed.value.status_code == 502 and hub.sent == []
    assert await _rows(db) == [(1, WHO, WAITING), (2, WHO, WAITING)]
    assert await _sweep(db) == 2 and len(hub.sent) == 2


# ── OrcaHub refuses ────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("answer", [REFUSED_BY_RULE, 409, 401], ids=["rule", "another-organizations-key", "unknown-key"])
async def test_a_removal_refused_for_good_lets_the_list_win(hub: Hub, authentik: Any, audits: Any, answer: Any) -> None:  # noqa: F811
    hub.by_key.update({KEY: answer, "oak_second": REMOVED})
    db = await _world()
    note = (await _remove(db))["orcahub_note"]
    assert note and note != member_removals.NOT_TAKEN_YET
    for sent in range(1, member_removals.REFUSALS_THAT_COUNT):
        assert await _rows(db) == [(1, WHO, WAITING)], f"after {sent} refusals"
        await _sync(db, [_member(WHO)])
        assert not await _is_in(db, 1)
        await _sweep(db)
    assert await _rows(db) == [(1, WHO, REFUSED)]
    (refused,) = [row for row in audits if row.get("result") == "failure"]
    assert refused["error_code"] == "REFUSED_BY_ORCAHUB" and refused["target_organization_id"] == 1
    assert await _sweep(db) == 0, "it is not sent again"
    await _sync(db, [_member(WHO)])
    assert await _is_in(db, 1)
    assert await _rows(db) == [(1, WHO, REFUSED)], "the page still says why they are back"
    assert [row.state for row in await user_groups.list_member_removals(user=ADMIN, db=db)] == [REFUSED]


async def test_a_refusal_is_forgotten_after_a_week_or_when_orcahub_removes_them(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    db = await _world()
    for org_id, age in ((1, timedelta(days=6)), (2, timedelta(days=8))):
        db.add(MemberRemoval(organization_id=org_id, user_email=WHO, requested_by="x", requested_at=now() - age,
                             settled_at=now() - age, state=REFUSED))
    for org_id, age in ((1, timedelta(minutes=50)), (2, timedelta(minutes=70))):
        db.add(MemberRemoval(organization_id=org_id, user_email=STAYS, requested_by="x", requested_at=now() - age,
                             settled_at=now() - age, state=TAKEN))
    await db.commit()
    await member_removals.prune(_maker(db))
    assert await _rows(db) == [(1, WHO, REFUSED)]
    taken = await db.execute(select(MemberRemoval.organization_id).where(MemberRemoval.state == TAKEN))
    assert taken.scalars().all() == [1], "longer than any list or grant runs"
    await _sync(db, [_member(WHO.lower(), action="remove")])
    assert await _rows(db) == []


async def test_orcahub_naming_them_as_gone_ends_the_wait(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub)
    db = await _world()
    await _remove(db)
    result = await _sync(db, [_member(WHO.lower(), action="remove")])
    assert result.members_remove_failed == 0
    assert await _rows(db) == [(2, WHO, WAITING)]


# ── letting them in again ──────────────────────────────────────────────────────────────────────

async def test_assigning_them_again_cancels_the_removal(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub)
    db = await _world()
    await _remove(db)
    body = user_groups.AssignRoleRequest(user_email=WHO.lower(), role="tenant", organization_id=1)
    await user_groups.assign_user_role(body, user=ADMIN, db=db)
    assert await _rows(db) == [(2, WHO, WAITING)]
    await _sync(db, [_member(WHO.lower())])
    assert await _is_in(db, 1)


async def test_a_removal_on_its_way_is_not_overtaken(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    """OrcaHub could apply the removal after the addition, and nobody would notice."""
    _down(hub)
    db = await _world()
    await _remove(db)
    row = (await db.execute(select(MemberRemoval).where(MemberRemoval.organization_id == 1))).scalar_one()
    row.locked_by, row.lease_until = "another-worker", now() + timedelta(minutes=1)
    await db.commit()
    body = user_groups.AssignRoleRequest(user_email=WHO, role="tenant", organization_id=1)
    with pytest.raises(HTTPException) as refused:
        await user_groups.assign_user_role(body, user=ADMIN, db=db)
    assert refused.value.status_code == 409 and refused.value.detail["error"] == "member_removal_in_progress"
    assert not await _is_in(db, 1)
    row.lease_until = now() - timedelta(seconds=1)
    await db.commit()
    await user_groups.assign_user_role(body, user=ADMIN, db=db)
    assert await _is_in(db, 1), "a lease a dead worker left does not hold anybody up"


async def test_orcahubs_own_removal_leaves_a_send_under_way_alone(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub)
    db = await _world()
    await _remove(db)
    row = (await db.execute(select(MemberRemoval).where(MemberRemoval.organization_id == 1))).scalar_one()
    row.locked_by, row.lease_until = "another-worker", now() + timedelta(minutes=1)
    await db.commit()
    await _sync(db, [_member(WHO, action="remove")])
    body = user_groups.AssignRoleRequest(user_email=WHO, role="tenant", organization_id=1)
    with pytest.raises(HTTPException) as refused:
        await user_groups.assign_user_role(body, user=ADMIN, db=db)
    assert refused.value.status_code == 409, "our removal could still land after the addition"


# ── the API route ──────────────────────────────────────────────────────────────────────────────

async def test_the_member_route_takes_the_same_path(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    db = await _world()
    await organizations.remove_member(1, WHO, user=ADMIN, db=db)
    assert await _rows(db) == [(1, WHO, WAITING)] and not await _is_in(db, 1)
    assert await _sweep(db) == 1 and hub.organizations == ["ext-legacy"]
    await organizations.remove_member(3, WHO, user=ADMIN, db=db)
    assert await _rows(db) == []


async def test_the_member_route_removes_every_spelling_of_the_address(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    db = await _world()
    db.add(OrganizationMember(organization_id=1, user_email=WHO.lower(), role="tenant"))
    await db.commit()
    await organizations.remove_member(1, WHO, user=ADMIN, db=db)
    assert not await _is_in(db, 1)


@pytest.mark.parametrize("route", ["user-groups", "organization"])
async def test_orcahub_gets_the_address_as_its_own_list_spelled_it(
    route: str, hub: Hub, authentik: Any, audits: Any  # noqa: F811
) -> None:
    """It compares letter case, and answers a spelling it does not know as if the person were gone."""
    db = await _world()
    if route == "organization":
        await organizations.remove_member(1, WHO.upper(), user=ADMIN, db=db)
        for row in (await db.execute(select(MemberRemoval))).scalars():
            row.next_attempt_at = now()
        await db.commit()
        await member_removals.sweep(_maker(db))
    else:
        await user_groups.remove_user_from_all(WHO.upper(), user=ADMIN, db=db)
    assert {body["members"][0]["email"] for _key, _url, body in hub.sent} == {WHO}


async def test_a_removal_orcahub_repeats_does_not_hold_back_a_new_invitation(
    hub: Hub, authentik: Any, audits: Any  # noqa: F811
) -> None:
    db = await _world()
    await _remove(db)
    await _later(db)
    await _sync(db, [_member(WHO.lower(), action="remove"), _member(WHO)])
    assert await _is_in(db, 1)


async def test_a_caller_without_an_address_can_still_remove(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    nameless = AuthenticatedUser(user_id="svc", email=None, groups=["role_admin"], raw_claims={"sub": "svc"})
    _down(hub)
    db = await _world()
    await _remove(db, nameless)
    assert await _rows(db) == [(1, WHO, WAITING), (2, WHO, WAITING)]


async def test_adding_them_through_the_member_route_cancels_it(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    db = await _world()
    await organizations.remove_member(1, WHO, user=ADMIN, db=db)
    await organizations.add_member(1, organizations.MemberAddRequest(user_email=WHO), user=ADMIN, db=db)
    assert await _rows(db) == [] and await _is_in(db, 1)


# ── who sees what waits ────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("caller, organizations_seen", [
    (ADMIN, ["Legacy", "Second"]), (user(RUNNER), ["Legacy"]), (user(STAYS), []), (user("nobody@example.test"), []),
], ids=["admin", "runs-one", "tenant-row", "stranger"])
async def test_a_partner_sees_only_what_waits_in_the_organizations_it_runs(
    hub: Hub, authentik: Any, audits: Any, caller: AuthenticatedUser, organizations_seen: List[str]  # noqa: F811
) -> None:
    _down(hub)
    db = await _world()
    await _remove(db)
    seen = await user_groups.list_member_removals(user=caller, db=db)
    assert [row.organization_name for row in seen] == organizations_seen
    assert all(row.user_email == WHO and row.state == WAITING for row in seen)


async def test_one_send_at_a_time(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    """A row another worker holds is left alone, and its answer is not written over."""
    _down(hub)
    db = await _world()
    await _remove(db)
    hub.sent.clear()
    for row in (await db.execute(select(MemberRemoval))).scalars():
        row.locked_by, row.lease_until = "another-worker", now() + timedelta(minutes=1)
    await db.commit()
    assert await _sweep(db) == 0 and hub.sent == []


async def test_a_worker_that_died_while_sending_is_taken_over(hub: Hub, authentik: Any, audits: Any) -> None:  # noqa: F811
    _down(hub)
    db = await _world()
    await _remove(db)
    for row in (await db.execute(select(MemberRemoval))).scalars():
        row.locked_by, row.lease_until = "dead-worker", now() - timedelta(seconds=1)
    await db.commit()
    _down(hub, REMOVED)
    assert await _sweep(db) == 2 and await _rows(db) == []


async def test_an_answer_that_comes_after_the_row_was_taken_over_changes_nothing(
    hub: Hub, authentik: Any, audits: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    db = await _world()
    await _stored(db, WAITING)

    async def _slow(*_a: Any) -> Any:
        row = (await db.execute(select(MemberRemoval))).scalar_one()
        row.locked_by, row.lease_until = "another-worker", now() + timedelta(minutes=1)
        await db.commit()
        return MemberPush(True, None)

    monkeypatch.setattr(member_removals, "push_removal", _slow)
    await _sweep(db)
    row = (await db.execute(select(MemberRemoval).execution_options(populate_existing=True))).scalar_one()
    assert (row.state, row.locked_by) == (WAITING, "another-worker") and audits == []


def test_the_body_never_repeats_what_orcahub_wrote() -> None:
    assert "platform admins" not in json.dumps(member_removals.NOT_TAKEN_YET)


# ── when a stored removal counts ───────────────────────────────────────────────────────────────
async def _stored(db: Any, state: str, **times: Any) -> MemberRemoval:
    row = MemberRemoval(organization_id=1, user_email=WHO, requested_by=RUNNER, state=state,
                        **{"requested_at": now(), **times})
    db.add(row)
    await db.commit()
    return row


async def test_a_list_read_before_the_removal_was_taken_is_still_too_old() -> None:
    db = await _world()
    await _stored(db, TAKEN, settled_at=now() - timedelta(minutes=5))
    assert await member_removals.kept_out(db, 1, [WHO]) == set()
    assert await member_removals.kept_out(db, 1, [WHO], since=now() - timedelta(minutes=6)) == {WHO.lower()}


@pytest.mark.parametrize("state, asked_minutes_ago, stops", [
    (WAITING, 1, True), (TAKEN, 1, True), (REFUSED, 1, False), (WAITING, 10, False),
])
async def test_only_a_removal_after_the_approval_that_was_not_refused_ends_it(state, asked_minutes_ago, stops) -> None:
    db = await _world()
    await _stored(db, state, requested_at=now() - timedelta(minutes=asked_minutes_ago))
    assert await member_removals.removed_after(db, 1, WHO, now() - timedelta(minutes=5)) is stops


@pytest.mark.parametrize("state, refusals, hurried", [(WAITING, 0, True), (WAITING, 1, False), (TAKEN, 0, False)])
async def test_a_call_from_orcahub_hurries_only_a_removal_it_never_answered(state, refusals, hurried) -> None:
    db = await _world()
    later = now() + timedelta(minutes=30)
    row = await _stored(db, state, refusals=refusals, next_attempt_at=later)
    await member_removals.send_soon(db, 1, WHO)
    await member_removals.send_soon(db, 1, "nobody@example.test")
    assert (aware(row.next_attempt_at) < later) is hurried


async def test_two_spellings_of_one_address_are_sent_once_in_lower_case() -> None:
    """One removal is kept per person and organization, so the same spelling has to win either way round."""
    db = await _world()
    for removed in ([(1, WHO.lower(), now()), (1, WHO, now())], [(1, WHO, now()), (1, WHO.lower(), now())]):
        await member_removals.record(db, removed, by=RUNNER)
        await db.commit()
        assert await _rows(db) == [(1, WHO.lower(), WAITING)]
