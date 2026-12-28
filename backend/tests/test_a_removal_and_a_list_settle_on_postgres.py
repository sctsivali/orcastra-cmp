"""A removal and OrcaHub's member list at the same moment: the person is out, and the removal is stored.

The advisory lock, SKIP LOCKED and the lower-case unique index cannot be seen on the hermetic suite's
single SQLite connection. Same opt-in as the journal module (`JOURNAL_TEST_DATABASE_URL`); it writes its
own uniquely named rows and deletes them afterwards.
"""

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, List

import pytest
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.auth import AuthenticatedUser
from app.models.db_models import Organization, OrganizationMember
from app.models.member_removal_models import TAKEN, MemberRemoval
from app.routers import integrations, user_groups
from app.services import authentik_sync, member_removals
from app.services.cluster_access.common import now
from app.services.integration_roles import ROLE_TENANT
from app.services.organization_service import OrganizationService
from app.services.orcahub_sync import NOT_DELIVERED, MemberPush
from tests.test_a_member_push_needs_an_org_this_key_claimed import _member
from tests.test_an_integration_key_never_demotes import FakeAuthentik

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")


@pytest.fixture(autouse=True)
def hub(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    """OrcaHub does not take anything, until a test sets another answer."""
    state: Dict[str, Any] = {"answer": NOT_DELIVERED, "sent": []}

    class Authentik(FakeAuthentik):
        async def remove_user_from_all_roles(self, _email: str) -> bool:
            return True

    async def push(org: Any, _keys: Any, email: str) -> MemberPush:
        state["sent"].append((org.id, email))
        await asyncio.sleep(0.05)
        return state["answer"]

    service = Authentik({ROLE_TENANT})
    monkeypatch.setattr(authentik_sync, "get_authentik_sync", lambda: service)
    monkeypatch.setattr(user_groups, "get_authentik_sync", lambda: service)
    monkeypatch.setattr(member_removals, "push_removal", push)
    return state


@asynccontextmanager
async def organization() -> AsyncIterator[Dict[str, Any]]:
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, autoflush=False, class_=AsyncSession)
    tag = uuid.uuid4().hex[:10]
    async with maker() as db:
        org = Organization(name=f"removal-{tag}", slug=f"removal-{tag}", source="orcahub", external_id=tag,
                           api_key_id=f"oak_{tag}", created_by="system")
        db.add(org)
        await db.commit()
    try:
        yield {"maker": maker, "org": org.id, "external": tag, "key": f"oak_{tag}", "who": f"who-{tag}@example.test"}
    finally:
        async with maker() as db:
            await db.execute(delete(Organization).where(Organization.id == org.id))
            await db.commit()
        await engine.dispose()


async def _put_in(w: Dict[str, Any]) -> None:
    async with w["maker"]() as db:
        await db.execute(delete(MemberRemoval).where(MemberRemoval.organization_id == w["org"]))
        db.add(OrganizationMember(organization_id=w["org"], user_email=w["who"], role="tenant"))
        await db.commit()


async def _count(w: Dict[str, Any], model: Any) -> int:
    async with w["maker"]() as db:
        return await db.scalar(select(func.count()).select_from(model).where(model.organization_id == w["org"]))


@pytest.mark.parametrize("answer", [NOT_DELIVERED, MemberPush(delivered=True)], ids=["not-taken", "taken-at-once"])
async def test_a_list_running_beside_a_removal_never_brings_them_back(hub: Dict[str, Any], answer: MemberPush) -> None:
    hub["answer"] = answer
    admin = AuthenticatedUser(user_id="a", email="ops@example.test", groups=["role_admin"], raw_claims={})
    async with organization() as w:
        async def remove() -> None:
            async with w["maker"]() as db:
                await user_groups.remove_user_from_all(w["who"], user=admin, db=db)

        async def push_list() -> None:
            async with w["maker"]() as db:
                await integrations._upsert_synced_members(db, [_member(w["who"], org=w["external"])], w["key"])

        for _ in range(12):
            await _put_in(w)
            await asyncio.wait_for(asyncio.gather(push_list(), remove(), push_list(), push_list()), timeout=20)
            assert (await _count(w, OrganizationMember), await _count(w, MemberRemoval)) == (0, 1)


async def test_the_lock_makes_a_list_wait_for_the_removal_before_it_reads() -> None:
    async with organization() as w:
        await _put_in(w)
        async with w["maker"]() as removing, w["maker"]() as listing:
            await member_removals.hold_rosters(removing, [w["org"]])
            waiter = asyncio.create_task(member_removals.hold_rosters(listing, [w["org"]]))
            await asyncio.sleep(0.2)
            assert not waiter.done()
            await member_removals.record(removing, [(w["org"], w["who"], datetime.now(timezone.utc))], by="x")
            await removing.commit()
            await asyncio.wait_for(waiter, timeout=5)
            assert await member_removals.kept_out(listing, w["org"], [w["who"].upper()]) == {w["who"]}
            await listing.rollback()


async def test_workers_sweeping_together_send_it_once(hub: Dict[str, Any]) -> None:
    async with organization() as w:
        await _put_in(w)
        async with w["maker"]() as db:
            await member_removals.record(db, [(w["org"], w["who"], datetime.now(timezone.utc))], by="x")
            await db.execute(update(MemberRemoval).values(next_attempt_at=now() - timedelta(seconds=1)))
            await db.commit()
        await asyncio.gather(*(member_removals.sweep(w["maker"]) for _ in range(4)))
        assert hub["sent"] == [(w["org"], w["who"])]
        hub["answer"] = MemberPush(delivered=True)
        async with w["maker"]() as db:
            await db.execute(update(MemberRemoval).values(next_attempt_at=now() - timedelta(seconds=1)))
            await db.commit()
        await member_removals.sweep(w["maker"])
        async with w["maker"]() as db:
            state = await db.scalar(select(MemberRemoval.state).where(MemberRemoval.organization_id == w["org"]))
        assert state == TAKEN


async def test_a_removal_and_a_claim_or_deletion_of_the_organization_take_turns() -> None:
    """Both take the organization's own row first. The other way round PostgreSQL would end one of them."""
    async with organization() as w:
        await _put_in(w)
        async with w["maker"]() as claiming, w["maker"]() as removing:
            await claiming.execute(select(Organization.id).where(Organization.id == w["org"]).with_for_update())
            waiter = asyncio.create_task(member_removals.hold_rosters(removing, [w["org"]]))
            await asyncio.sleep(0.2)
            assert not waiter.done()
            await asyncio.wait_for(member_removals.hold_rosters(claiming, [w["org"]]), timeout=5)
            await claiming.commit()
            await asyncio.wait_for(waiter, timeout=5)
            await member_removals.record(removing, [(w["org"], w["who"], datetime.now(timezone.utc))], by="x")
            await removing.commit()


async def test_deleting_the_organization_waits_for_a_removal_instead_of_ending_it() -> None:
    async with organization() as w:
        await _put_in(w)
        async with w["maker"]() as deleting, w["maker"]() as removing:
            await member_removals.hold_rosters(removing, [w["org"]])
            deletion = asyncio.create_task(OrganizationService(deleting).delete_organization(w["org"]))
            await asyncio.sleep(0.5)
            assert not deletion.done()
            await asyncio.wait_for(
                removing.execute(delete(OrganizationMember).where(OrganizationMember.organization_id == w["org"])), 5
            )
            await removing.commit()
            assert await asyncio.wait_for(deletion, timeout=5)
        assert await _count(w, MemberRemoval) == 0


async def test_one_person_waits_once_whatever_the_letter_case() -> None:
    async with organization() as w:
        rows: List[MemberRemoval] = [
            MemberRemoval(organization_id=w["org"], user_email=email, requested_by="x", requested_at=now())
            for email in (w["who"], w["who"].upper())
        ]
        async with w["maker"]() as db:
            db.add_all(rows)
            with pytest.raises(IntegrityError):
                await db.commit()


async def test_removing_the_organization_takes_its_waits_along() -> None:
    async with organization() as w:
        async with w["maker"]() as db:
            await member_removals.record(db, [(w["org"], w["who"], datetime.now(timezone.utc))], by="x")
            await db.commit()
            await db.execute(delete(Organization).where(Organization.id == w["org"]))
            await db.commit()
        assert await _count(w, MemberRemoval) == 0
