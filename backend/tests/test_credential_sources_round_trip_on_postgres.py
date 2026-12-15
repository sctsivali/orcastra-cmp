"""The credential source store against a real PostgreSQL migrated to head (revision 051 included).

The hermetic suite runs the store on SQLite, where `keys` is plain JSON and the format CHECK is
SQLite's. This module runs the same store calls against the disposable database CI migrates, through
the journal module's opt-in (`JOURNAL_TEST_DATABASE_URL`), with uniquely named rows it deletes.
"""

import os
import uuid

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.credential_source_models import CredentialSource
from app.services.instance_credentials import sources

URL = os.environ.get("JOURNAL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="JOURNAL_TEST_DATABASE_URL is not set")
if URL and not any(word in URL.rsplit("/", 1)[-1].lower() for word in ("scratch", "test")):
    raise RuntimeError("JOURNAL_TEST_DATABASE_URL must name a scratch or test database")


class _Quiet:
    def log_activity(self, **_record: object) -> str:
        return "evt"


async def test_a_source_round_trips_with_its_keys_as_jsonb(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources, "get_activity_logger", lambda: _Quiet())
    engine = create_async_engine(URL, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False, autoflush=False, class_=AsyncSession)
    source_id = f"qa-{uuid.uuid4().hex[:12]}"
    fields = {"label": "QA", "path": "/root/.qa.json", "format": "json", "keys": ["admin.user", "admin.password"]}
    try:
        async with maker() as db:
            row = await sources.create_source(db, source_id, fields, "qa@example.test")
            assert row.enabled is True and row.created_at is not None
        async with maker() as db:
            kind = (await db.execute(text(
                "SELECT jsonb_typeof(keys) FROM credential_sources WHERE id = :id"), {"id": source_id})).scalar_one()
            assert kind == "array"
            spec = await sources.enabled_spec(db, source_id)
            assert spec is not None and spec.keys == ("admin.user", "admin.password")
            await sources.update_source(db, source_id, {**fields, "enabled": False}, "qa@example.test")
            assert await sources.enabled_spec(db, source_id) is None
        async with maker() as db:
            with pytest.raises(IntegrityError):
                await db.execute(text(
                    "INSERT INTO credential_sources (id, label, path, format, keys) "
                    "VALUES (:id, 'x', '/x', 'yaml', '[\"A\"]'::jsonb)"), {"id": source_id + "-bad"})
            await db.rollback()
        async with maker() as db:
            await sources.delete_source(db, source_id)
            assert await db.get(CredentialSource, source_id) is None
    finally:
        async with maker() as cleanup:
            await cleanup.execute(delete(CredentialSource).where(CredentialSource.id.like(f"{source_id}%")))
            await cleanup.commit()
        await engine.dispose()
