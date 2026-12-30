"""Ending a purchase on one cluster keeps the one being made on another.

One policy serves a project on every cluster and each cluster has a lock of its own, so the end could
read "no rule elsewhere" and delete the policy just as the new purchase added its rule to it: OrcaHub
had sold the project and the buyer could not open it. SQLite cannot show two transactions at once.
Same opt-in as the other Postgres modules (`JOURNAL_TEST_DATABASE_URL`).
"""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.db_models import Organization, OrganizationCluster, TenantAccessPolicy, TenantPolicyRule
from app.services.purchase_end import end_purchase

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")


async def _until_somebody_waits(db) -> None:
    for _ in range(200):
        if (await db.execute(text("select count(*) from pg_locks where not granted"))).scalar_one():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("nobody waited for the policy")


@pytest.fixture
async def sold():
    tag = uuid.uuid4().hex
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    here, there = f"a-{tag}", f"b-{tag}"
    async with maker() as db:
        org = Organization(name=tag, slug=tag, source="orcahub", external_id=tag, created_by="orcahub")
        db.add(org)
        await db.flush()
        policy = TenantAccessPolicy(organization_id=org.id, name="auto:web", source="orcahub", created_by="orcahub")
        db.add_all([policy, *(OrganizationCluster(organization_id=org.id, cluster_id=c) for c in (here, there))])
        await db.flush()
        db.add(TenantPolicyRule(policy_id=policy.id, cluster_id=here, project_name="web", permissions=["view"]))
        await db.commit()
        ids = org.id, policy.id
    try:
        yield maker, *ids, here, there
    finally:
        async with maker() as db:
            await db.execute(delete(Organization).where(Organization.id == ids[0]))
            await db.commit()
        await engine.dispose()


def _rule(policy_id: int, cluster: str) -> TenantPolicyRule:
    return TenantPolicyRule(policy_id=policy_id, cluster_id=cluster, project_name="web", permissions=["view"])


async def _rules(maker, policy_id: int) -> list:
    async with maker() as db:
        return list((await db.execute(
            select(TenantPolicyRule.cluster_id).where(TenantPolicyRule.policy_id == policy_id)
        )).scalars())


async def test_a_purchase_landing_first_keeps_its_policy(sold) -> None:
    maker, org_id, policy_id, here, there = sold
    async with maker() as provision, maker() as watcher, maker() as ending:
        provision.add(_rule(policy_id, there))
        await provision.flush()
        end = asyncio.create_task(end_purchase(ending, org_id, here))
        await _until_somebody_waits(watcher)
        await provision.commit()
        ended = await asyncio.wait_for(end, 10)
    assert ended.rules == 1 and ended.policies == 0
    assert await _rules(maker, policy_id) == [there]


async def test_a_purchase_landing_second_is_refused_and_not_lost(sold) -> None:
    maker, org_id, policy_id, here, there = sold
    async with maker() as ending:
        assert (await end_purchase(ending, org_id, here)).policies == 1
    async with maker() as provision:
        provision.add(_rule(policy_id, there))
        with pytest.raises(IntegrityError):
            await provision.flush()
