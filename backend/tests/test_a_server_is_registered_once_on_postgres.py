"""Two people register one server under two ids at the same moment: one gets it, the other is refused.

The advisory locks that make the second one wait cannot be seen on the hermetic suite's SQLite
connection. Same opt-in as the other Postgres modules (`JOURNAL_TEST_DATABASE_URL`); writes no row.
"""

import asyncio
import os
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.services import same_server
from tests._cluster_access_world import user
from tests._registered_servers import MemoryVault, Servers, manager

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")

ONE, TWO, THREE = (f"https://203.0.113.{n}:8443" for n in (10, 11, 12))


async def _register_at_once(monkeypatch, endpoints, certificates):
    """Each caller recognizes the server, saves its record after a pause, and commits."""
    vault, servers, tag = MemoryVault(), Servers(monkeypatch), uuid.uuid4().hex
    for endpoint, certificate in zip(endpoints, certificates):
        servers.answer(endpoint, f"{tag}{certificate}")
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    certs = manager(vault)

    async def _one(n, endpoint):
        async with maker() as db:
            try:
                who = user(f"p{n}-{tag}@example.test")
                server = await same_server.look(endpoint, who)
                await same_server.hold(db, server)
                await same_server.refuse_a_second_registration(
                    db, who, certs, cluster_id=f"c{n}", server=server,
                    registered=await same_server.registered_clusters(certs),
                )
            except HTTPException as refused:
                return refused.detail["error"]
            await asyncio.sleep(0.2)
            vault.add(f"c{n}", endpoint, trusted=False, server_cert_seen=server.certificate)
            await db.commit()
            return "registered"

    try:
        return sorted(await asyncio.wait_for(
            asyncio.gather(*(_one(n, endpoint) for n, endpoint in enumerate(endpoints))), timeout=20
        ))
    finally:
        await engine.dispose()


async def test_at_the_same_address(monkeypatch) -> None:
    assert await _register_at_once(monkeypatch, [ONE, ONE], "aa") == ["registered", "server_already_registered"]


async def test_at_two_members_of_one_cluster(monkeypatch) -> None:
    assert await _register_at_once(monkeypatch, [ONE, TWO], "aa") == ["registered", "server_already_registered"]


async def test_a_wait_that_takes_too_long_ends(monkeypatch) -> None:
    """Every waiter keeps a database connection, so one slow registration cannot hold them all."""
    monkeypatch.setattr(same_server, "WAIT_SECONDS", 0.05)
    outcome = await _register_at_once(monkeypatch, [ONE, ONE], "aa")
    assert outcome == ["registered", "server_registration_busy"]


async def test_different_servers_do_not_wait_for_each_other(monkeypatch) -> None:
    assert await _register_at_once(monkeypatch, [ONE, TWO, THREE], "abc") == ["registered"] * 3
