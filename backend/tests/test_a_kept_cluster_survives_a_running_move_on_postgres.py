"""A registration keeps a cluster while the move into an organization already waits for it.

The move reads its rows before it gets the cluster's lock, which the hermetic suite's SQLite connection
cannot show. Same opt-in as the other Postgres modules (`JOURNAL_TEST_DATABASE_URL`).
"""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core import org_scope
from app.models.db_models import Organization, OrganizationCluster
from app.services import shared_cluster_audit

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")


async def _until_somebody_waits(db) -> None:
    for _ in range(200):
        waiting = await db.execute(text("select count(*) from pg_locks where locktype = 'advisory' and not granted"))
        if waiting.scalar_one():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the move never waited for the lock")


@pytest.mark.parametrize("keeps", [True, False], ids=["kept-meanwhile", "nothing-changed"])
async def test_a_move_that_waited_sees_what_the_registration_decided(monkeypatch, keeps) -> None:
    async def _safe(*_a, **_k):
        return None

    monkeypatch.setattr(shared_cluster_audit, "assert_cluster_safe_to_share", _safe)
    tag = uuid.uuid4().hex
    who, cluster = f"{tag}@example.test", f"c-{tag}"
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        async with maker() as db:
            home = Organization(name=tag, slug=tag, source="local", created_by=who)
            db.add_all([home, OrganizationCluster(organization_id=None, cluster_id=cluster, registered_by=who)])
            await db.commit()

        async def _move():
            async with maker() as db:
                return await org_scope.reconcile_personal_clusters(db, who)

        async with maker() as registration, maker() as watcher:
            async with shared_cluster_audit.serialize_cluster_share(registration, cluster):
                row = (await registration.execute(
                    select(OrganizationCluster).where(OrganizationCluster.cluster_id == cluster)
                )).scalar_one()
                move = asyncio.create_task(_move())
                await _until_somebody_waits(watcher)
                row.own_name_chosen = keeps
                await registration.commit()
            moved = await asyncio.wait_for(move, timeout=20)

        async with maker() as db:
            stands = (await db.execute(
                select(OrganizationCluster.organization_id).where(OrganizationCluster.cluster_id == cluster)
            )).scalar_one()
        assert (moved, stands) == ((0, None) if keeps else (1, home.id))
    finally:
        async with maker() as db:
            await db.execute(delete(OrganizationCluster).where(OrganizationCluster.cluster_id == cluster))
            await db.execute(delete(Organization).where(Organization.slug == tag))
            await db.commit()
        await engine.dispose()
