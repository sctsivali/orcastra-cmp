"""Two people answering, or one asking twice, at the same moment: one request, one answer, one member.

Row locks, the partial unique index and SKIP LOCKED cannot be seen on the hermetic suite's single
SQLite connection. Same opt-in as the journal module (`JOURNAL_TEST_DATABASE_URL`); it writes its own
uniquely named rows and deletes them afterwards.
"""

import asyncio
import os
import uuid
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta
from typing import Any, AsyncIterator, Dict

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core import view_only
from app.models.cluster_access_models import ClusterAccessRequest, ClusterViewer
from app.models.cluster_registration_models import ClusterRegistration
from app.models.db_models import IdentityBinding, Organization, OrganizationCluster, OrganizationMember
from app.routers import user_groups
from app.services.cluster_access import delivery, listing, requests, role_ended, sweeper
from app.services.cluster_access.common import now
from app.services.migration_fence import guard_organization_mutation
from app.services.organization_service import OrganizationService
from tests._cluster_access_world import ISSUER, admin, user

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")


@asynccontextmanager
async def cluster(*, synced: bool = False) -> AsyncIterator[Dict[str, Any]]:
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, autoflush=False, class_=AsyncSession)
    tag = uuid.uuid4().hex[:10]
    name = f"access-{tag}"
    people = [f"one-{tag}@example.test", f"two-{tag}@example.test"]
    async with maker() as db:
        org = Organization(name=name, slug=name, source="orcahub" if synced else "local", created_by="system",
                           external_id=tag if synced else None, api_key_id=f"oak_{tag}" if synced else None)
        db.add(org)
        await db.flush()
        db.add_all([OrganizationMember(organization_id=org.id, user_email=p, role="partner") for p in people])
        db.add(OrganizationCluster(organization_id=org.id, cluster_id=name, registered_by=people[0]))
        db.add(ClusterRegistration(cluster_id=name, registration_id=uuid.uuid4().hex))
        asker = f"asker-{tag}@example.test"
        db.add(IdentityBinding(issuer=ISSUER, email=asker, subject=f"sub-{asker}"))
        await db.commit()
    try:
        yield {"maker": maker, "cluster": name, "org": org.id, "people": people, "asker": asker}
    finally:
        async with maker() as db:
            for model in (ClusterViewer, ClusterAccessRequest, OrganizationCluster, ClusterRegistration):
                await db.execute(delete(model).where(model.cluster_id == name))
            await db.execute(delete(IdentityBinding).where(IdentityBinding.email == asker))
            await db.execute(delete(OrganizationMember).where(OrganizationMember.organization_id == org.id))
            await db.execute(delete(Organization).where(Organization.id == org.id))
            await db.commit()
        await engine.dispose()


async def _in_own_session(maker: Any, call: Any) -> str:
    async with maker() as db:
        try:
            row = await call(db)
            return row.id
        except HTTPException as refused:
            return refused.detail["error"]


async def _count(maker: Any, model: Any, *where: Any) -> int:
    async with maker() as db:
        return await db.scalar(select(func.count()).select_from(model).where(*where))


async def test_two_clicks_are_one_request() -> None:
    async with cluster() as w:
        ids = await asyncio.gather(*(
            _in_own_session(w["maker"], lambda db: requests.create(db, user(w["asker"]), w["cluster"]))
            for _ in range(4)
        ))
        assert len(set(ids)) == 1
        assert await _count(w["maker"], ClusterAccessRequest, ClusterAccessRequest.cluster_id == w["cluster"]) == 1


@pytest.mark.parametrize("levels", [("full", "full"), ("view", "view"), ("view", None), ("full", None)])
async def test_two_answers_at_once_leave_one(levels) -> None:
    async with cluster() as w:
        request_id = await _in_own_session(
            w["maker"], lambda db: requests.create(db, user(w["asker"]), w["cluster"])
        )

        def answer(person: str, level: Any) -> Any:
            if level is None:
                return lambda db: requests.decline(db, user(person), request_id)
            return lambda db: requests.approve(db, user(person), request_id, level)

        results = await asyncio.gather(*(
            _in_own_session(w["maker"], answer(person, level)) for person, level in zip(w["people"], levels)
        ))
        assert sorted(results) == sorted([request_id, "already_answered"])
        members = await _count(w["maker"], OrganizationMember, OrganizationMember.user_email == w["asker"])
        viewers = await _count(w["maker"], ClusterViewer, ClusterViewer.user_email == w["asker"])
        won = levels[results.index(request_id)]
        assert (members, viewers) == (int(won == "full"), int(won == "view"))


async def test_a_view_only_grant_is_read_raised_and_removed() -> None:
    async with cluster() as w:
        asker, runner = user(w["asker"].upper()), user(w["people"][0])
        async with w["maker"]() as db:
            row = await requests.create(db, asker, w["cluster"])
            await requests.approve(db, runner, row.id, "view")
        async with w["maker"]() as db:
            assert await view_only.viewer_projects(db, w["asker"]) == {w["cluster"]: None}
            assert (await listing.mine(db, asker)).view_only_clusters == [w["cluster"]]
            (viewer,) = (await listing.to_answer(db, runner)).viewers
            assert viewer.request_id == row.id
            await requests.remove_viewer(db, runner, viewer.id)
        async with w["maker"]() as db:
            assert await view_only.viewer_projects(db, w["asker"]) == {}
            assert (await listing.mine(db, asker)).requests[0].state == "expired"


@pytest.mark.parametrize("answer", ["view", "full", "raise", "decline"])
@pytest.mark.parametrize("synced", [False, True], ids=["local", "synced"])
async def test_an_answer_beside_a_role_that_is_taken_away_leaves_no_access(monkeypatch, answer, synced) -> None:
    """Whichever is first, both end, and nothing of the answer outlives the role."""
    class Authentik:
        async def remove_user_from_all_roles(self, _email: str) -> bool:
            return True

    async def _not_sent(_db: Any, _ids: Any) -> None:
        return None

    monkeypatch.setattr(user_groups, "get_authentik_sync", Authentik)
    monkeypatch.setattr(user_groups.member_removals, "send_now", _not_sent)
    for head_starts in ((0.0, 0.0), (0.0, 0.03), (0.03, 0.0)):
        async with cluster(synced=synced) as w:
            runner = user(w["people"][0])
            async with w["maker"]() as db:
                row = await requests.create(db, user(w["asker"]), w["cluster"])
                if answer == "raise":
                    await requests.approve(db, runner, row.id, "view")

            async def reply() -> str:
                await asyncio.sleep(head_starts[0])

                def call(db: Any) -> Any:
                    if answer == "decline":
                        return requests.decline(db, runner, row.id)
                    return requests.approve(db, runner, row.id, "view" if answer == "view" else "full")

                return await _in_own_session(w["maker"], call)

            async def take_the_role() -> str:
                await asyncio.sleep(head_starts[1])
                async with w["maker"]() as db:
                    return (await user_groups.remove_user_from_all(w["asker"], admin(), db))["detail"]

            answered, removed = await asyncio.wait_for(asyncio.gather(reply(), take_the_role()), 20)
            assert answered in (row.id, "already_answered") and "removed" in removed, answered
            assert await _count(w["maker"], ClusterViewer, ClusterViewer.user_email == w["asker"]) == 0
            members = await _count(w["maker"], OrganizationMember, OrganizationMember.user_email == w["asker"])
            async with w["maker"]() as db:
                left = await db.get(ClusterAccessRequest, row.id)
                # Full Access given to a local organization right after the removal is a new decision.
                assert left.state not in ("pending", "delivering") and (left.state, left.level) != ("approved", "view")
                assert members == 0 or (left.state, left.level) == ("approved", "full")


async def test_two_workers_send_an_approval_once(monkeypatch) -> None:
    sent = []

    async def send(event: delivery.Event) -> delivery.Answer:
        sent.append(event.payload()["eventId"])
        await asyncio.sleep(0.2)
        return delivery.Answer("waiting", "added", roster_push="scheduled")

    monkeypatch.setattr(delivery, "send", send)
    async with cluster(synced=True) as w:
        async with w["maker"]() as db:
            row = await requests.create(db, user(w["asker"]), w["cluster"])
            await requests.approve(db, user(w["people"][0]), row.id, "full")
        await asyncio.gather(*(sweeper.sweep_once(w["maker"]) for _ in range(3)))
        assert len(sent) == 1
        async with w["maker"]() as db:
            settled = await db.get(ClusterAccessRequest, row.id)
            assert (settled.state, settled.outcome, settled.locked_by) == ("waiting", "added", None)
            db.add(OrganizationMember(organization_id=w["org"], user_email=w["asker"], role="partner"))
            settled.next_attempt_at = settled.created_at
            await db.commit()
        await sweeper.sweep_once(w["maker"])
        await sweeper.expire_and_prune(w["maker"])
        async with w["maker"]() as db:
            assert (await db.get(ClusterAccessRequest, row.id)).state == "approved"


async def test_the_daily_limit_holds_for_requests_sent_at_once() -> None:
    async with AsyncExitStack() as stack:
        worlds = [await stack.enter_async_context(cluster()) for _ in range(requests.MAX_PER_DAY + 3)]
        asker = user(worlds[0]["asker"])
        results = await asyncio.gather(*(
            _in_own_session(w["maker"], lambda db, name=w["cluster"]: requests.create(db, asker, name)) for w in worlds
        ))
        assert results.count("too_many_requests") == 3


async def test_a_slow_app_holds_up_one_row_and_no_lease(monkeypatch) -> None:
    """Rows are taken one at a time, so another worker sends the next while this one waits."""
    answered, started = asyncio.Event(), []

    async def send(event: delivery.Event) -> delivery.Answer:
        started.append(event.cluster_id)
        if len(started) == 1:
            await asyncio.wait_for(answered.wait(), 10)
        return delivery.Answer("waiting", "added", roster_push="scheduled")

    monkeypatch.setattr(delivery, "send", send)
    async with cluster(synced=True) as one, cluster(synced=True) as two:
        for w in (one, two):
            async with w["maker"]() as db:
                row = await requests.create(db, user(w["asker"]), w["cluster"])
                await requests.approve(db, user(w["people"][0]), row.id, "full")
        slow = asyncio.create_task(sweeper.sweep_once(one["maker"]))
        while not started:
            await asyncio.sleep(0.02)
        await asyncio.wait_for(sweeper.sweep_once(two["maker"]), 5)
        assert sorted(started) == sorted([one["cluster"], two["cluster"]])
        answered.set()
        await slow


async def _delete(maker: Any, org: int) -> str:
    """As the route does it: under the fence every write of an organization takes."""
    async with maker() as db:
        async with guard_organization_mutation(db, organization_id=org):
            return "deleted" if await OrganizationService(db).delete_organization(org) else "gone"


@pytest.mark.parametrize("answer", ["view", "full", "raise", "decline"])
@pytest.mark.parametrize("synced", [False, True], ids=["local", "synced"])
async def test_an_answer_and_the_deletion_of_the_organization_both_end(monkeypatch, answer, synced) -> None:
    """Whichever is first, nobody gets a server error and nothing is left half given."""
    real = requests._refuse_a_stale_request

    async def paused(*args: Any) -> None:
        # The request is locked by now, and the deletion gets the time to take the organization.
        await real(*args)
        await asyncio.sleep(0.15)

    for head_start in (0.0, 0.05, 0.25):
        async with cluster(synced=synced) as w:
            runner = user(w["people"][0])
            async with w["maker"]() as db:
                row = await requests.create(db, user(w["asker"]), w["cluster"])
                if answer == "raise":
                    await requests.approve(db, runner, row.id, "view")
            monkeypatch.setattr(requests, "_refuse_a_stale_request", paused)

            def reply(db: Any) -> Any:
                if answer == "decline":
                    return requests.decline(db, runner, row.id)
                return requests.approve(db, runner, row.id, "view" if answer == "view" else "full")

            async def later() -> str:
                await asyncio.sleep(head_start)
                return await _delete(w["maker"], w["org"])

            answered, deleted = await asyncio.gather(_in_own_session(w["maker"], reply), later())
            monkeypatch.setattr(requests, "_refuse_a_stale_request", real)
            assert deleted == "deleted" and answered in (row.id, "cluster_changed", "request_not_found", "needs_partner"), answered
            async with w["maker"]() as db:
                left = await db.get(ClusterAccessRequest, row.id)
                assert left.organization_id is None
                assert await db.scalar(select(func.count()).select_from(ClusterViewer).where(
                    ClusterViewer.cluster_id == w["cluster"])) == 0
            await sweeper.expire_and_prune(w["maker"])
            async with w["maker"]() as db:
                left = await db.get(ClusterAccessRequest, row.id)
                assert left is None or left.state in ("pending", "approved", "declined", "expired")


async def test_housekeeping_beside_a_role_that_is_taken_away_does_not_deadlock() -> None:
    """Both touch one person's request and View Only. Taking the role holds the request first."""
    async with cluster() as w:
        async with w["maker"]() as db:
            common = {"cluster_id": w["cluster"], "created_at": now(), "registration_id": "an-earlier-registration"}
            db.add(ClusterAccessRequest(
                id=str(uuid.uuid4()), requester_email=w["asker"], match_code="000000", round=1, attempts=0,
                state="pending", updated_at=now(), expires_at=now() - timedelta(minutes=1), **common,
            ))
            db.add(ClusterViewer(user_email=w["asker"], granted_by=w["people"][0], registrant=w["people"][0], **common))
            await db.commit()
        requests_are_held, go_on = asyncio.Event(), asyncio.Event()

        async def take_the_role() -> None:
            async with w["maker"]() as db:
                held = await role_ended.hold_requests(db, w["asker"])
                requests_are_held.set()
                await go_on.wait()
                await role_ended.end_all(db, w["asker"], held)
                await db.commit()

        async def keep_house() -> None:
            await requests_are_held.wait()
            asyncio.get_running_loop().call_later(0.3, go_on.set)
            await sweeper.expire_and_prune(w["maker"])

        await asyncio.wait_for(asyncio.gather(take_the_role(), keep_house()), timeout=30)
        assert await _count(w["maker"], ClusterViewer, ClusterViewer.user_email == w["asker"]) == 0
        async with w["maker"]() as db:
            assert await db.scalar(
                select(ClusterAccessRequest.reason).where(ClusterAccessRequest.requester_email == w["asker"])
            ) == role_ended.REASON
