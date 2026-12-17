"""The sign-in store against a real PostgreSQL migrated to head (revision 053 included).

The hermetic suite runs the store on SQLite. This module runs the race, the case-insensitive
latest read and the advisory-locked prune on the disposable database CI migrates, through the
journal module's opt-in (`JOURNAL_TEST_DATABASE_URL`), with uniquely named rows it deletes.
"""

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.account_models import AccountSignIn
from app.services import account_sign_ins as store

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")

CLIENT = store.client_from("203.0.113.9", "x-orcastra-client-ip", "Mozilla/5.0")


async def test_a_raced_report_stores_one_row_and_old_rows_are_pruned() -> None:
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, autoflush=False, class_=AsyncSession)
    tag = uuid.uuid4().hex[:12]
    subject = f"qa-sub-{tag}"
    email = f"QA-{tag}@Example.test"
    now = datetime.now(timezone.utc)
    row_id = store.sign_in_id("iss", subject, "sid:one")
    try:
        async with maker() as a, maker() as b:
            first = await store.record(a, row_id=row_id, issuer="iss", subject=subject, email=email,
                                       signed_in_at=now, client=CLIENT)
            second = await store.record(b, row_id=row_id, issuer="iss", subject=subject, email=email,
                                        signed_in_at=now, client=CLIENT)
        assert (first, second) == (True, False)
        old_id = store.sign_in_id("iss", subject, "sid:old")
        async with maker() as db:
            await store.record(db, row_id=old_id, issuer="iss", subject=subject, email=email,
                               signed_in_at=now - timedelta(days=400), client=CLIENT)
            latest = await store.latest_by_email(db, [email.lower()])
            assert abs((latest[email.lower()] - now).total_seconds()) < 1
            history = await store.history(db, issuer="iss", subject=subject, limit=10)
            assert [r.id for r in history] == [row_id], "a row past retention is never shown"
        assert (await store.prune_once(maker) or 0) >= 1
        async with maker() as db:
            left = (await db.execute(select(AccountSignIn.id).where(AccountSignIn.subject == subject))).scalars().all()
            assert left == [row_id]
    finally:
        async with maker() as cleanup:
            await cleanup.execute(delete(AccountSignIn).where(AccountSignIn.subject == subject))
            await cleanup.commit()
        await engine.dispose()
