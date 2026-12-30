"""Ending a removed person's keys against a real PostgreSQL: the upsert, the lease and the add-on rows.

Opt-in like the other modules of this kind (`JOURNAL_TEST_DATABASE_URL`, a scratch database migrated to
head). It inserts its own uniquely named rows and deletes them afterwards; it never truncates.
"""

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.rbac import Role
from app.editions import Edition
from app.models.access_ending_models import EVERYTHING, WAITING, AccessEnding
from app.models.db_models import Organization, OrganizationCluster, OrganizationMember
from app.models.extension_models import Extension, ExtensionInstallation
from app.services import ended_access, extension_install, maker_rights
from app.services.organization_service import OrganizationService

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")

LEAVER, PUBLISHER = "leaver@example.test", "publisher@example.test"


@asynccontextmanager
async def two_teams(clusters: int = 12) -> AsyncIterator[Dict[str, Any]]:
    """Two organizations that hold the same clusters."""
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, autoflush=False, class_=AsyncSession)
    tag = uuid.uuid4().hex[:12]
    names = [f"end-{tag}-{number:02d}" for number in range(clusters)]
    orgs: List[int] = []
    try:
        async with maker() as setup:
            for number in (1, 2):
                org = Organization(name=f"End {tag} {number}", slug=f"end-{tag}-{number}", source="local",
                                   created_by="qa@example.test", is_active=True)
                setup.add(org)
                await setup.flush()
                orgs.append(org.id)
                setup.add_all(OrganizationCluster(organization_id=org.id, cluster_id=name) for name in names)
            await setup.commit()
        yield {"maker": maker, "tag": tag, "orgs": orgs, "clusters": names}
    finally:
        async with maker() as cleanup:
            await cleanup.execute(delete(AccessEnding).where(AccessEnding.user_email.in_((LEAVER, "qa@example.test"))))
            await cleanup.execute(delete(ExtensionInstallation).where(ExtensionInstallation.organization_id.in_(orgs)))
            await cleanup.execute(delete(Extension).where(Extension.slug.like(f"end-{tag}%")))
            await cleanup.execute(delete(OrganizationMember).where(OrganizationMember.organization_id.in_(orgs)))
            await cleanup.execute(delete(OrganizationCluster).where(OrganizationCluster.cluster_id.in_(names)))
            await cleanup.execute(delete(Organization).where(Organization.id.in_(orgs)))
            await cleanup.commit()
        await engine.dispose()


async def _rows(maker: Any, clusters: List[str]) -> List[AccessEnding]:
    async with maker() as db:
        return list((await db.execute(
            select(AccessEnding).where(AccessEnding.cluster_id.in_(clusters))
            .order_by(AccessEnding.organization_id, AccessEnding.cluster_id)
        )).scalars())


async def test_two_removals_of_one_person_at_once_leave_one_row_per_organization_and_cluster() -> None:
    async with two_teams() as teams:
        async def leave(organization: int) -> None:
            async with teams["maker"]() as db:
                await ended_access.record(db, [(organization, LEAVER.upper(), datetime.now(timezone.utc))], by="admin@example.test")
                await db.commit()

        await asyncio.wait_for(asyncio.gather(*(leave(org) for org in teams["orgs"] * 3)), timeout=30)
        rows = await _rows(teams["maker"], teams["clusters"])
        assert [(row.organization_id, row.cluster_id, row.user_email, row.state, row.attempts) for row in rows] == [
            (org, name, LEAVER, WAITING, 0) for org in teams["orgs"] for name in teams["clusters"]
        ]


async def test_two_workers_never_take_the_same_row() -> None:
    async with two_teams() as teams:
        async with teams["maker"]() as db:
            await ended_access.record(db, [(teams["orgs"][0], LEAVER, datetime.now(timezone.utc))], by="admin@example.test")
            await db.commit()
        taken = await asyncio.gather(*(ended_access._claim(teams["maker"], LEAVER) for _ in range(4)))
        ids = [lost.id for batch in taken for lost in batch if lost.cluster_id in teams["clusters"]]
        assert len(ids) == len(set(ids)) == len(teams["clusters"])


async def test_taking_a_role_again_starts_over_and_leaves_one_row() -> None:
    async with two_teams(1) as teams:
        for _attempt in range(2):
            async with teams["maker"]() as db:
                await ended_access.record_everything(db, LEAVER.upper(), by="admin@example.test")
                await db.commit()
        async with teams["maker"]() as db:
            [row] = (await db.execute(select(AccessEnding).where(AccessEnding.user_email == LEAVER))).scalars()
            assert (row.cluster_id, row.organization_id, row.state) == (EVERYTHING, None, WAITING)


async def test_two_administrators_who_take_one_role_at_once_leave_one_row() -> None:
    async with two_teams(1) as teams:
        async def take() -> None:
            async with teams["maker"]() as db:
                await ended_access.record_everything(db, LEAVER, by="admin@example.test")
                await asyncio.sleep(0.05)
                await db.commit()

        await asyncio.wait_for(asyncio.gather(*(take() for _ in range(4))), timeout=30)
        async with teams["maker"]() as db:
            rows = (await db.execute(select(AccessEnding).where(AccessEnding.user_email == LEAVER))).scalars().all()
            assert len(rows) == 1


async def test_two_looks_at_once_give_each_cluster_one_row(monkeypatch: pytest.MonkeyPatch) -> None:
    async with two_teams(1) as teams:
        monkeypatch.setattr(ended_access, "_theirs", lambda *_args: {teams["clusters"][0]: ([], [])})
        lost = ended_access._Lost(1, "lock", EVERYTHING, LEAVER, None, "admin@example.test", ended_access.now(), None, False)
        await asyncio.wait_for(asyncio.gather(*(
            ended_access._find_everything(teams["maker"], lost, None) for _ in range(4)
        )), timeout=30)
        assert len(await _rows(teams["maker"], teams["clusters"])) == 1


@pytest.mark.parametrize("finished", [False, True])
async def test_an_unfinished_removal_keeps_since_when_it_counts(finished: bool) -> None:
    first, second = datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 2, 1, tzinfo=timezone.utc)
    async with two_teams(1) as teams:
        for since, state in ((first, "done" if finished else WAITING), (second, WAITING)):
            async with teams["maker"]() as db:
                await ended_access.record(db, [(teams["orgs"][0], LEAVER, since)], by="admin@example.test")
                for row in (await db.execute(select(AccessEnding).where(AccessEnding.user_email == LEAVER))).scalars():
                    row.state = state
                await db.commit()
        [row] = await _rows(teams["maker"], teams["clusters"])
        assert row.member_since == (second if finished else first)


async def test_a_removal_beside_a_taken_role_waits_for_nobody_who_waits_for_it() -> None:
    """Both write one person's open rows, and only share a roster by accident."""
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)
    async with two_teams(3) as teams:
        make, organization = teams["maker"], teams["orgs"][0]
        async with make() as db:
            await ended_access.record(db, [(organization, LEAVER, since)], by="qa@example.test")
            await db.commit()
        async with make() as db:  # Rows move when they are worked on: now the last cluster is read first.
            for name in reversed(teams["clusters"]):
                await db.execute(update(AccessEnding).where(AccessEnding.cluster_id == name).values(attempts=1))
                await db.commit()

        async def removed() -> None:
            async with make() as db:
                await ended_access.record(db, [(organization, LEAVER, since)], by="partner@example.test")
                await db.commit()

        async def role_taken() -> None:
            async with make() as db:
                await ended_access.record_everything(db, LEAVER, by="admin@example.test")
                await db.commit()

        async with make() as worker:
            await worker.execute(select(AccessEnding).where(AccessEnding.cluster_id == teams["clusters"][1]).with_for_update())
            first = asyncio.create_task(removed())
            await asyncio.sleep(0.3)
            await asyncio.wait_for(role_taken(), timeout=10)  # Before the worker lets go.
            await worker.rollback()
        await asyncio.wait_for(first, timeout=10)
        async with make() as db:
            everything = (await db.execute(select(AccessEnding).where(
                AccessEnding.user_email == LEAVER, AccessEnding.organization_id.is_(None)
            ))).scalars().all()
            assert [(row.cluster_id, row.member_since) for row in everything] == [(EVERYTHING, None)]


async def test_a_deletion_records_everybody_in_it_while_one_of_them_is_being_removed() -> None:
    async with two_teams(1) as teams:
        gone = teams["orgs"][0]
        async with teams["maker"]() as db:
            db.add(OrganizationMember(organization_id=gone, user_email=LEAVER, role="partner"))
            await db.commit()

        async def deleted() -> bool:
            async with teams["maker"]() as db:
                return await OrganizationService(db).delete_organization(gone, deleted_by="ops@example.test")

        async def removed() -> bool:
            async with teams["maker"]() as db:
                return await OrganizationService(db).remove_member(gone, LEAVER, "qa@example.test")

        results = await asyncio.wait_for(asyncio.gather(deleted(), removed(), return_exceptions=True), timeout=20)
        assert results[0] is True, results
        async with teams["maker"]() as db:
            rows = (await db.execute(select(AccessEnding).where(AccessEnding.user_email == LEAVER))).scalars().all()
        assert {row.cluster_id for row in rows} >= {EVERYTHING, teams["clusters"][0]}
        assert all(row.organization_id is None and row.member_since is not None for row in rows)


async def test_an_open_removal_outlives_its_organization_and_grows_no_wider(monkeypatch: pytest.MonkeyPatch) -> None:
    async def partner(_email: str) -> Role:
        return Role.PARTNER

    monkeypatch.setattr(maker_rights, "role_now", partner)
    async with two_teams(1) as teams:
        async with teams["maker"]() as db:
            await ended_access.record(
                db, [(teams["orgs"][0], LEAVER, datetime(2026, 1, 1, tzinfo=timezone.utc))], by="qa@example.test"
            )
            await db.commit()
            assert await OrganizationService(db).delete_organization(teams["orgs"][0])
        made_elsewhere = {
            "id": "key", "created_by": LEAVER, "is_active": True, "cluster_permissions": [{"cluster_id": "never-held-there"}],
        }
        stores = ended_access._Stores(vault=None, keys=[made_elsewhere], certificates=[], complete=True)
        monkeypatch.setattr(ended_access, "_read_stores", lambda: stores)
        await ended_access.sweep(teams["maker"], LEAVER)
        async with teams["maker"]() as db:
            rows = (await db.execute(select(AccessEnding).where(AccessEnding.user_email == LEAVER))).scalars().all()
        assert sorted((row.cluster_id, row.organization_id, row.attempts) for row in rows) == [
            (EVERYTHING, None, 1), (teams["clusters"][0], None, 1)
        ]


CASES = {
    "own": (LEAVER.upper(), LEAVER.upper(), 0), "somebody-elses": (PUBLISHER, LEAVER, 0),
    "installed-by-another": (LEAVER, PUBLISHER, 0), "other-team": (LEAVER, LEAVER, 1), "taken-out": (LEAVER, LEAVER, 0),
}


@pytest.mark.parametrize("case,role,runs,everywhere,suspended", [
    ("left", Role.PARTNER, None, False, {"own"}),
    ("left-one-that-is-deleted-now", Role.TENANT, "deleted", True, set()),
    ("no-role", Role.TENANT, None, True, {"own", "other-team"}),
    ("no-role-in-what-they-created", Role.TENANT, "created", True, {"own", "other-team"}),
    ("still-a-partner-there", Role.PARTNER, "partner", False, set()),
    ("a-member-there", Role.PARTNER, "member", False, {"own"}),
    ("a-partner-elsewhere", Role.PARTNER, "elsewhere", False, {"own"}),
    ("created-another", Role.PARTNER, "created-another", False, {"own"}),
    ("sold-to-it", Role.PARTNER, "sold", False, {"own"}),
    ("created-it", Role.PARTNER, "created", False, set()),
    ("administrator", Role.ADMIN, None, True, set()),
    ("no-answer", None, None, False, set()),
    ("given-back-since", Role.PARTNER, "partner", True, {"own", "other-team"}),
])
async def test_an_add_on_they_publish_and_installed_stops_where_they_can_no_longer_run_it(
    monkeypatch: pytest.MonkeyPatch, case: str, role: Any, runs: Any, everywhere: bool, suspended: set,
) -> None:
    audits: List[Dict[str, Any]] = []
    monkeypatch.setattr(ended_access.activity_logger, "log_activity", lambda **row: audits.append(row))
    evicted: List[str] = []
    monkeypatch.setattr(extension_install, "evict_install_cache", evicted.append)

    async def role_now(_email: str) -> Any:
        return role

    monkeypatch.setattr(maker_rights, "role_now", role_now)

    async def lowest_role_since(_email: str, _since: datetime) -> Any:
        return Role.TENANT

    if case == "given-back-since":
        monkeypatch.setattr(ended_access, "current_edition", lambda: Edition(lowest_role_since=lowest_role_since))
    async with two_teams(1) as teams:
        installs: Dict[str, int] = {}
        async with teams["maker"]() as db:
            if runs in ("created", "created-another"):
                (await db.get(Organization, teams["orgs"][int(runs != "created")])).created_by = LEAVER.upper()
            elif runs == "sold":  # A purchase names whoever made the seller's key as the buyer's creator.
                buyer = await db.get(Organization, teams["orgs"][0])
                buyer.created_by, buyer.source, buyer.external_id = LEAVER, "orcahub", f"ext-{teams['tag']}"
            elif runs and runs != "deleted":
                team, there = (1, "partner") if runs == "elsewhere" else (0, runs)
                db.add(OrganizationMember(organization_id=teams["orgs"][team], user_email=LEAVER.upper(), role=there))
            # Who else runs it is no reason to leave the add-on of somebody who does not.
            db.add(OrganizationMember(organization_id=teams["orgs"][0], user_email=PUBLISHER, role="partner"))
            for name, (publisher, installer, team) in CASES.items():
                ext = Extension(slug=f"end-{teams['tag']}-{name}", name=name, publisher="QA", version="1.0.0",
                                owner_email=publisher, requested_capabilities=["inventory.read"],
                                requested_scope=[], manifest={}, manifest_digest="0" * 64)
                db.add(ext)
                await db.flush()
                row = ExtensionInstallation(
                    extension_id=ext.id, organization_id=teams["orgs"][team], granted_capabilities=["inventory.read"],
                    granted_scope=[{"cluster_id": "c1", "permissions": ["read"], "projects": ["*"]}],
                    api_key_id=f"oak_end_{teams['tag']}_{name}", consent_version="1.0.0",
                    consent_manifest_digest="0" * 64, installed_by=installer,
                    status="revoked" if name == "taken-out" else "active",
                )
                db.add(row)
                await db.flush()
                installs[name] = row.id
            await db.commit()
        organization = None if everywhere else teams["orgs"][0]
        joined = ended_access.now() if runs == "deleted" else None
        lost = ended_access._Lost(
            1, "lock", EVERYTHING, LEAVER, organization, "admin@example.test", ended_access.now(), joined, False,
        )
        outcome = await ended_access._suspend_own_add_ons(teams["maker"], lost)
        async with teams["maker"]() as db:
            status = {name: (await db.get(ExtensionInstallation, row)).status for name, row in installs.items()}
        assert {name for name, state in status.items() if state == "suspended"} == suspended
        assert (outcome.reason == ended_access.ROLE_UNKNOWN) == (role is None)
        assert {row["target_id"] for row in audits} == {str(installs[name]) for name in suspended}
        assert {row["target_organization_id"] for row in audits} == {teams["orgs"][CASES[name][2]] for name in suspended}
        assert len(evicted) == len(suspended)
