"""Two organizations may carry one name. Each gets a slug of its own, also when they are made at once.

The number used to be how many slugs start alike, which "Acme" beside "Acme 3" already takes.
"""

import asyncio
import os
import uuid

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.db_models import Organization, OrganizationMember
from app.services.organization_service import OrganizationService
from tests._sqlite_session import org_tables, sqlite_session

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")


async def _slugs(*names: str) -> list:
    service = OrganizationService(sqlite_session(*org_tables()))
    return [(await service.create_organization(name, None, "maker@example.test")).slug for name in names]


@pytest.mark.parametrize("names, slugs", [
    (("Acme", "Acme", "Acme"), ["acme", "acme-2", "acme-3"]),
    (("Acme", "Acme 3", "Acme"), ["acme", "acme-3", "acme-2"]),
    (("Acme", "Acme 2", "Acme"), ["acme", "acme-2", "acme-3"]),
    (("Acme", "Acmeville", "Acme"), ["acme", "acmeville", "acme-2"]),
])
async def test_a_name_that_is_taken_gets_the_next_free_number(names, slugs) -> None:
    assert await _slugs(*names) == slugs


async def test_the_longest_name_still_fits_with_its_number() -> None:
    first, second = await _slugs("x" * 100, "x" * 100)
    assert first == "x" * 100 and second != first
    assert len(second) <= Organization.__table__.c.slug.type.length and second.endswith("-2")


@pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
async def test_a_double_click_makes_two_organizations_and_no_error() -> None:
    name = f"Twice {uuid.uuid4().hex[:10]}"
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async def click() -> str:
        async with maker() as db:
            made = await OrganizationService(db).create_organization(name, None, "maker@example.test")
            return str(made.slug)

    try:
        slugs = await asyncio.wait_for(asyncio.gather(*(click() for _ in range(4))), 20)
        assert len(set(slugs)) == 4
        async with maker() as db:
            made = (await db.execute(select(OrganizationMember.role).join(
                Organization, Organization.id == OrganizationMember.organization_id).where(Organization.name == name))).scalars().all()
            assert made == ["member"] * 4, "each with its creator, and nothing left of the attempts that lost"
    finally:
        async with maker() as db:
            await db.execute(delete(Organization).where(Organization.name == name))
            await db.commit()
        await engine.dispose()
