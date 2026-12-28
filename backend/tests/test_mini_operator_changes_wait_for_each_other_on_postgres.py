"""Operator changes that meet on a real PostgreSQL: who waits, who is refused, and that nobody deadlocks.

Opt-in like the other modules of this kind (`JOURNAL_TEST_DATABASE_URL`, a scratch database migrated to
head). It inserts its own uniquely named rows and deletes them afterwards; it never truncates.
"""

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Iterator

import pytest
from fastapi import HTTPException
from sqlalchemy import Text, cast, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.auth import AuthenticatedUser
from app.core.rbac import Role
from app.core.request_context import RequestContext, set_request_context
from app.editions import use_edition
from app.editions.mini import EDITION, audit, identities, operator_endings
from app.editions.mini.client_cert import now_utc
from app.editions.mini.placement import lock_operators
from app.editions.mini.routers import operator_access, operators
from app.models.db_models import Organization, OrganizationMember
from app.models.mini_identity_models import AuditLogEntry, LocalIdentity, LocalIdentityCertificate
from app.routers import organizations
from app.services import member_removals, migration_fence
from tests._mini_world import session_of

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")


@asynccontextmanager
async def _team() -> AsyncIterator[Any]:
    """An organization with a Partner who runs it and a Tenant issued for it, beside a second Partner."""
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, autoflush=False, class_=AsyncSession)
    tag = uuid.uuid4().hex[:12]
    people = {name: f"{name}-{tag}@example.com" for name in ("admin", "partner", "tenant", "other")}
    try:
        async with maker() as db:
            org = Organization(name=f"Mini {tag}", slug=f"mini-{tag}", source="local", created_by="qa@example.com", is_active=True)
            db.add(org)
            await db.flush()
            uuids: Dict[str, str] = {}
            fingerprints = {name: uuid.uuid4().hex * 2 for name in people}
            for name, email in people.items():
                role = "partner" if name == "other" else name
                row = LocalIdentity(uuid=str(uuid.uuid4()), email=email, common_name=email, role=role, status="active",
                                    owner_org_id=org.id if role == "tenant" else None)
                db.add(row)
                await db.flush()
                db.add(LocalIdentityCertificate(identity_id=row.id, fingerprint=fingerprints[name], common_name="c", status="active"))
                uuids[name] = row.uuid
            db.add_all([OrganizationMember(organization_id=org.id, user_email=people["partner"], role="partner"),
                        OrganizationMember(organization_id=org.id, user_email=people["tenant"], role="tenant")])
            await db.commit()
            org_id = org.id

        def who(name: str) -> AuthenticatedUser:
            return session_of(uuids[name], people[name], "partner" if name == "other" else name, fingerprints[name])

        async def ask(route: Callable[..., Awaitable[Any]], *args: Any, by: str, **fields: Any) -> Any:
            set_request_context(RequestContext(user_id=people[by]))  # Who the audit rows name.
            async with maker() as db:
                try:
                    return await route(*args, user=who(by), db=db, **fields)
                except HTTPException as exc:
                    return exc.status_code

        yield SimpleNamespace(ask=ask, maker=maker, org=org_id, uuids=uuids, people=people, tag=tag, who=who)
    finally:
        async with maker() as db:
            made = select(LocalIdentity.id).where(LocalIdentity.email.like(f"%{tag}%"))
            await db.execute(delete(AuditLogEntry).where(cast(AuditLogEntry.details, Text).like(f"%{tag}%")))
            await db.execute(delete(LocalIdentityCertificate).where(LocalIdentityCertificate.identity_id.in_(made)))
            await db.execute(delete(LocalIdentity).where(LocalIdentity.email.like(f"%{tag}%")))
            await db.execute(delete(OrganizationMember).where(OrganizationMember.user_email.like(f"%{tag}%")))
            await db.execute(delete(Organization).where(Organization.slug == f"mini-{tag}"))
            await db.commit()
        await engine.dispose()


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Mini, with a Vault that signs once `go` is set."""
    use_edition(EDITION)
    state = SimpleNamespace(asked=asyncio.Event(), go=asyncio.Event())

    async def issue(email: str, **_options: Any) -> Any:
        state.asked.set()
        await state.go.wait()
        return SimpleNamespace(certificate=SimpleNamespace(
            fingerprint=uuid.uuid4().hex * 2, serial="1", not_after=now_utc() + operators.timedelta(days=30), common_name=email))

    monkeypatch.setattr(operators, "issue_bundle", issue)
    monkeypatch.setattr(operators, "bundle_response", lambda bundle, operator_uuid: bundle.certificate.fingerprint)
    audit.attach_sink()
    yield state
    use_edition(None)


async def _active(team: Any, name: str) -> int:
    async with team.maker() as db:
        return len((await db.execute(select(LocalIdentityCertificate.id).join(
            LocalIdentity, LocalIdentity.id == LocalIdentityCertificate.identity_id
        ).where(LocalIdentity.uuid == team.uuids[name], LocalIdentityCertificate.status == "active"))).all())


async def test_a_promotion_during_the_signing_leaves_no_certificate_with_the_partner(vault) -> None:
    async with _team() as team:
        asking = asyncio.create_task(team.ask(operators.reissue_certificate, team.uuids["tenant"], by="partner"))
        await vault.asked.wait()
        promoted = await team.ask(operators.update_operator, team.uuids["tenant"], operators.UpdateRequest(role="admin"), by="admin")
        assert promoted.role == "admin"
        vault.go.set()
        assert await asyncio.wait_for(asking, 20) == 404
        assert await _active(team, "tenant") == 0


@pytest.mark.parametrize("how", ["revoke", "leave"])
async def test_a_certificate_issued_while_the_issuer_is_removed_ends_or_never_exists(vault, how) -> None:
    """Whichever comes first, the Partner is left with no key that signs in as the Tenant."""
    vault.go.set()
    async with _team() as team:
        assert len(await team.ask(operators.reissue_certificate, team.uuids["tenant"], by="partner")) == 64
        if how == "revoke":
            taking = team.ask(operators.update_operator, team.uuids["partner"],
                              operators.UpdateRequest(status="revoked", end_issued_certificates=True), by="admin")
        else:
            taking = team.ask(operator_access.take_member_out, team.org, team.people["partner"], True, by="admin")
        issued, _taken = await asyncio.wait_for(asyncio.gather(
            team.ask(operators.reissue_certificate, team.uuids["tenant"], by="partner"), taking), 30)
        assert not isinstance(_taken, int), _taken
        assert isinstance(issued, str) or issued in (401, 404)
        assert await _active(team, "tenant") == 1, "only the one the Partner never issued"


async def test_a_certificate_waits_for_a_change_that_is_still_open(vault) -> None:
    """The role is already changed and not yet committed: reading without waiting would see the old one."""
    vault.go.set()
    async with _team() as team, team.maker() as changing:
        await lock_operators(changing)
        await changing.execute(update(LocalIdentity).where(LocalIdentity.uuid == team.uuids["tenant"]).values(role="admin"))
        asking = asyncio.create_task(team.ask(operators.reissue_certificate, team.uuids["tenant"], by="partner"))
        done, _pending = await asyncio.wait({asking}, timeout=1.5)
        assert not done, "it waits for the open change"
        await changing.commit()
        assert await asyncio.wait_for(asking, 20) == 404
        assert await _active(team, "tenant") == 1, "none was added; the test changed the role only"


async def test_a_removal_that_waits_for_a_busy_cluster_holds_up_no_revoke(vault, monkeypatch) -> None:
    """A slow write on one cluster takes minutes. Nobody's access may outlive that, and nothing deadlocks."""
    async def clusters_of(db: Any, *, organization_id: int) -> Any:
        return frozenset({f"qa-{organization_id}"})

    monkeypatch.setattr(migration_fence, "_organization_cluster_ids", clusters_of)
    async with _team() as team, team.maker() as writing:
        async with migration_fence.guard_organization_mutation(writing, organization_id=team.org):
            taking = asyncio.create_task(team.ask(operator_access.take_member_out, team.org, team.people["partner"], True, by="admin"))
            placing = asyncio.create_task(team.ask(operator_access.place_operator, team.uuids["other"], team.org,
                                                   operator_access.PlaceRequest(role="partner"), by="admin"))
            done, _pending = await asyncio.wait({taking, placing}, timeout=1.5)
            assert not done, "both wait for the cluster"
            revoked = await asyncio.wait_for(team.ask(
                operators.update_operator, team.uuids["tenant"], operators.UpdateRequest(status="revoked"), by="admin"), 10)
            assert revoked.status == "revoked"
            await writing.commit()
        taken, placed = await asyncio.wait_for(asyncio.gather(taking, placing), 30)
        assert taken is None and placed.role == "partner"


@pytest.mark.parametrize("asks", ["issue", "place"])
async def test_a_partner_being_removed_brings_nobody_in(vault, asks) -> None:
    """The removal holds the roster and is not committed: who runs the organization is read after it."""
    vault.go.set()
    async with _team() as team, team.maker() as removing:
        await member_removals.hold_rosters(removing, [team.org])
        await removing.execute(delete(OrganizationMember).where(OrganizationMember.user_email == team.people["partner"]))
        if asks == "issue":
            fresh = operators.IssueRequest(email=f"new-{team.tag}@example.com", role="tenant", organization_id=team.org)
            asking = asyncio.create_task(team.ask(operators.issue_operator, fresh, by="partner"))
        else:
            async with team.maker() as db:
                await db.execute(delete(OrganizationMember).where(OrganizationMember.user_email == team.people["tenant"]))
                await db.commit()
            asking = asyncio.create_task(team.ask(
                operator_access.place_operator, team.uuids["tenant"], team.org, operator_access.PlaceRequest(role="tenant"), by="partner"))
        done, _pending = await asyncio.wait({asking}, timeout=1.5)
        assert not done, "it waits for the removal"
        await removing.commit()
        assert await asyncio.wait_for(asking, 20) in (403, 404)


async def test_a_partner_restore_waits_for_an_administrators_open_delete(vault) -> None:
    async with _team() as team, team.maker() as changing:
        tenant = team.uuids["tenant"]
        assert (await team.ask(operators.update_operator, tenant, operators.UpdateRequest(status="revoked"), by="partner")).status == "revoked"
        await lock_operators(changing)
        await changing.execute(update(LocalIdentity).where(LocalIdentity.uuid == tenant).values(
            status="deleted", status_changed_by_role="admin"))
        restoring = asyncio.create_task(team.ask(operators.restore_operator, tenant, by="partner"))
        done, _pending = await asyncio.wait({restoring}, timeout=1.5)
        assert not done, "it waits for the open change"
        await changing.commit()
        assert await asyncio.wait_for(restoring, 20) == 403


async def test_adding_a_member_waits_for_an_open_delete(vault) -> None:
    async with _team() as team, team.maker() as changing:
        await lock_operators(changing)
        await changing.execute(update(LocalIdentity).where(LocalIdentity.uuid == team.uuids["other"]).values(status="deleted"))
        adding = asyncio.create_task(team.ask(
            organizations.add_member, team.org, organizations.MemberAddRequest(user_email=team.people["other"]), by="admin"))
        done, _pending = await asyncio.wait({adding}, timeout=1.5)
        assert not done, "it waits for the open change"
        await changing.commit()
        assert await asyncio.wait_for(adding, 20) == 409


async def test_a_partner_restore_and_an_administrators_delete_end_deleted(vault) -> None:
    """Whichever goes first, a Partner does not undo what an Administrator did."""
    async with _team() as team:
        tenant = team.uuids["tenant"]
        for _ in range(5):
            assert (await team.ask(operators.restore_operator, tenant, by="admin")).status == "active"
            assert (await team.ask(operators.update_operator, tenant, operators.UpdateRequest(status="revoked"), by="partner")).status == "revoked"
            await asyncio.wait_for(asyncio.gather(
                team.ask(operators.restore_operator, tenant, by="partner"),
                team.ask(operators.delete_operator, tenant, by="admin")), 20)
            async with team.maker() as db:
                status = (await db.execute(select(LocalIdentity.status).where(LocalIdentity.uuid == tenant))).scalar_one()
            assert status == "deleted"


async def test_the_audit_log_remembers_a_role_that_was_given_back(vault, monkeypatch) -> None:
    """Revoked and reactivated before their keys had ended: the keys still have to end."""
    async with _team() as team:
        monkeypatch.setattr(identities, "async_session_maker", team.maker)
        other, email = team.uuids["other"], team.people["other"]
        start = now_utc()
        assert await operator_endings.lowest_role_since(email, start) is None
        for change, lowest in [({"role": "admin"}, Role.ADMIN), ({"role": "partner"}, Role.PARTNER),
                               ({"display_name": "New Name"}, Role.PARTNER), ({"status": "revoked"}, Role.TENANT)]:
            await team.ask(operators.update_operator, other, operators.UpdateRequest(**change), by="admin")
            assert await operator_endings.lowest_role_since(email.upper(), start) == lowest, change
        assert (await team.ask(operators.update_operator, other, operators.UpdateRequest(status="active"), by="admin")).status == "active"
        assert await operator_endings.lowest_role_since(email, start) == Role.TENANT
        later = now_utc() + operators.timedelta(seconds=identities.MEMO_SECONDS + 1)
        assert await operator_endings.lowest_role_since(email, later) is None, "what they make from now on is theirs"
        await team.ask(operators.delete_operator, other, by="admin")
        assert await operator_endings.lowest_role_since(email, now_utc()) == Role.TENANT
        assert await operator_endings.lowest_role_since(team.people["tenant"], start) is None, "only their own"


async def test_an_operator_made_a_tenant_never_ends_up_running_an_organization(vault) -> None:
    """The role is read and the place written under one lock, so the change of role is before or after both."""
    async with _team() as team:
        other = team.uuids["other"]
        for _ in range(8):
            await team.ask(operators.update_operator, other, operators.UpdateRequest(role="partner"), by="admin")
            await team.ask(operator_access.place_operator, other, team.org, operator_access.PlaceRequest(role="tenant"), by="admin")
            placed, _changed = await asyncio.wait_for(asyncio.gather(
                team.ask(operator_access.place_operator, other, team.org, operator_access.PlaceRequest(role="partner"), by="admin"),
                team.ask(operators.update_operator, other, operators.UpdateRequest(role="tenant"), by="admin")), 20)
            async with team.maker() as db:
                logged = (await db.execute(select(AuditLogEntry.action).where(
                    cast(AuditLogEntry.details, Text).like(f"%{team.people['other']}%"),
                    AuditLogEntry.action.in_(("identity.update", "organization.member.role")),
                ).order_by(AuditLogEntry.id.desc()).limit(1))).scalar_one()
            # 409: the role changed first. Otherwise the place came first and the change of role followed it.
            assert placed == 409 or logged == "identity.update", (placed, logged)


async def test_issuing_takes_the_roster_before_the_audit_log(vault) -> None:
    """Removing a member holds the roster and then writes its record. The other order would deadlock."""
    vault.go.set()
    async with _team() as team, team.maker() as removing:
        await member_removals.hold_rosters(removing, [team.org])
        fresh = operators.IssueRequest(email=f"new-{team.tag}@example.com", role="tenant", organization_id=team.org)
        issuing = asyncio.create_task(team.ask(operators.issue_operator, fresh, by="partner"))
        done, _pending = await asyncio.wait({issuing}, timeout=1.5)
        assert not done, "it waits for the removal"
        await asyncio.wait_for(audit.security_event(
            "organization.member.remove", target_type="organization", target_id=str(team.org), details={"tag": team.tag},
            session=removing), 10)
        await removing.commit()
        assert not isinstance(await asyncio.wait_for(issuing, 20), int)


async def test_issuing_placing_and_adding_at_once_never_deadlock(vault) -> None:
    vault.go.set()
    async with _team() as team:
        for number in range(6):
            fresh = operators.IssueRequest(email=f"new{number}-{team.tag}@example.com", role="tenant", organization_id=team.org)
            role = "partner" if number % 2 == 0 else "tenant"
            answers = await asyncio.wait_for(asyncio.gather(
                team.ask(operators.issue_operator, fresh, by="partner"),
                team.ask(operator_access.place_operator, team.uuids["other"], team.org,
                         operator_access.PlaceRequest(role=role), by="admin"),
                team.ask(organizations.add_member, team.org,
                         organizations.MemberAddRequest(user_email=f"guest{number}-{team.tag}@example.com"), by="admin"),
                team.ask(operators.reissue_certificate, team.uuids["tenant"], by="partner"),
            ), 30)
            assert not [answer for answer in answers if isinstance(answer, int)], answers
        assert await _active(team, "tenant") == 7


@pytest.mark.parametrize("ended", [True, False])
@pytest.mark.parametrize("by", ["sign-in", "housekeeping"])
async def test_retiring_a_renewed_certificate_waits_for_an_open_revoke(vault, monkeypatch, by, ended) -> None:
    """The Revoke has ended the new certificate and kept the old one, and is not committed yet."""
    async with _team() as team, team.maker() as revoking:
        monkeypatch.setattr(identities, "async_session_maker", team.maker)
        [old] = (await revoking.execute(select(LocalIdentityCertificate).join(
            LocalIdentity, LocalIdentity.id == LocalIdentityCertificate.identity_id).where(LocalIdentity.uuid == team.uuids["admin"]))).scalars()
        fresh = uuid.uuid4().hex * 2
        revoking.add(LocalIdentityCertificate(identity_id=old.identity_id, fingerprint=fresh, common_name="c", status="active",
                                              renewed_from_id=old.id, created_at=now_utc() - operators.timedelta(days=9)))
        await revoking.commit()
        identities.forget()
        before = await identities.snapshot_by_certificate(fresh)
        await lock_operators(revoking)
        if ended:
            await revoking.execute(update(LocalIdentityCertificate).where(LocalIdentityCertificate.fingerprint == fresh).values(status="revoked"))
        retiring = asyncio.create_task(identities.record_login(before, fresh) if by == "sign-in" else identities.retire_overlapping(24))
        await asyncio.sleep(0.5)
        assert not retiring.done()
        await revoking.commit()
        await asyncio.wait_for(retiring, 10)
        assert await _active(team, "admin") == 1, "one of the two, whichever still opens something"


async def test_two_renewals_of_one_certificate_at_once_give_one(vault, monkeypatch) -> None:
    async with _team() as team:
        async with team.maker() as db:
            row = (await db.execute(select(LocalIdentityCertificate).join(
                LocalIdentity, LocalIdentity.id == LocalIdentityCertificate.identity_id
            ).where(LocalIdentity.uuid == team.uuids["tenant"]))).scalar_one()
            row.not_after = now_utc() + operators.timedelta(days=1)
            await db.commit()
        monkeypatch.setattr(operators, "presented_certificate", lambda _request, _settings: SimpleNamespace(
            fingerprint=row.fingerprint, not_before=now_utc() - operators.timedelta(days=300), not_after=row.not_after, common_name="c"))
        caller = team.who("tenant")

        async def renew() -> Any:
            async with team.maker() as db:
                try:
                    return await operators.renew_my_certificate(None, caller, db)
                except HTTPException as exc:
                    return exc.status_code

        both = asyncio.gather(renew(), renew())
        await vault.asked.wait()
        vault.go.set()
        answers = await asyncio.wait_for(both, 20)
        assert [answer for answer in answers if isinstance(answer, int)] == [409] and await _active(team, "tenant") == 2
