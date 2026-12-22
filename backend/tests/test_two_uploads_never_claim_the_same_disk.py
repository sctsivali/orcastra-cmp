"""Uploads in progress hold the disk space they have yet to write, so a second one cannot claim it."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.models.db_models import ImageUploadSession, IsoUploadSession
from app.services import upload_staging as staging
from tests._sqlite_session import sqlite_session

GIB = 1024**3
NOW = datetime.now(timezone.utc)


@pytest.fixture
def db(monkeypatch):
    session = sqlite_session(ImageUploadSession, IsoUploadSession)
    session.locks = 0

    async def lock(_db):
        session.locks += 1

    monkeypatch.setattr(staging, "_serialize", lock)
    monkeypatch.setattr(staging.shutil, "disk_usage", lambda _path: SimpleNamespace(free=47 * GIB))
    return session


def upload(db, model=ImageUploadSession, *, total=30 * GIB, sent=0, status="pending", idle=timedelta(0), expires=timedelta(hours=6)):
    extra = {"alias": "a", "instance_type": "container"} if model is ImageUploadSession else {"pool": "p", "volume_name": "v"}
    db.add(model(session_id=f"s{len(db.statements)}-{model.__tablename__}-{total}-{sent}", cluster_id="c", project="default",
                 max_bytes=total, total_bytes=total, upload_offset=sent, status=status,
                 updated_at=NOW - idle, expires_at=NOW + expires, **extra))
    db.sync.commit()


async def admit(db, total):
    await staging.refuse_without_staging_space(db, "/staging", total, 2 * GIB)


@pytest.mark.asyncio
async def test_an_empty_disk_admits_up_to_the_headroom(db):
    await admit(db, 45 * GIB)
    with pytest.raises(HTTPException) as refused:
        await admit(db, 45 * GIB + 1)
    assert refused.value.status_code == 507
    assert db.locks == 2, "every admission is serialized"


@pytest.mark.asyncio
@pytest.mark.parametrize("model", [ImageUploadSession, IsoUploadSession])
async def test_a_live_upload_holds_what_it_has_yet_to_send(db, model):
    upload(db, model, total=30 * GIB, sent=10 * GIB, status="uploading")
    await admit(db, 25 * GIB)
    with pytest.raises(HTTPException):
        await admit(db, 25 * GIB + 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("over", [
    {"status": "failed"}, {"status": "ready"}, {"status": "importing", "sent": 30 * GIB},
    {"idle": staging.RESERVATION_IDLE + timedelta(minutes=1)}, {"expires": -timedelta(minutes=1)},
], ids=["failed", "ready", "already-on-disk", "abandoned", "expired"])
async def test_an_upload_that_is_over_holds_nothing(db, over):
    upload(db, **over)
    await admit(db, 45 * GIB)
