"""Free staging space is promised to one upload at a time.

Image and ISO uploads stage on the same host disk, and a file grows over minutes or hours. Free space
alone would let two uploads that each fit be admitted together and fill the disk half-way, failing both.
So the bytes that live sessions still have to send count as taken.
"""

import shutil
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.db_models import ImageUploadSession, IsoUploadSession

# `updated_at` moves on every chunk, so a session silent this long is abandoned and holds no space. It
# stays resumable until its own expiry.
RESERVATION_IDLE = timedelta(minutes=30)
_LOCK_KEY = 0x55504C44  # "UPLD"


async def _serialize(db: AsyncSession) -> None:
    """One admission at a time across workers, held until the caller commits its session row."""
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})


async def reserved_bytes(db: AsyncSession) -> int:
    """What live upload sessions have yet to write."""
    now = datetime.now(timezone.utc)
    total = 0
    for model in (ImageUploadSession, IsoUploadSession):
        total += int((await db.execute(
            select(func.coalesce(func.sum(model.total_bytes - model.upload_offset), 0)).where(
                model.status.in_(("pending", "uploading")),
                model.expires_at > now,
                model.updated_at > now - RESERVATION_IDLE,
            )
        )).scalar_one() or 0)
    return total


async def refuse_without_staging_space(db: AsyncSession, directory: str, total_bytes: int, headroom: int) -> None:
    """507 unless `total_bytes` fits beside every live upload with `headroom` to spare.

    important: call it right before the session row is added, in the same transaction. A commit in
    between releases the lock and lets another upload claim the same space.
    """
    await _serialize(db)
    if shutil.disk_usage(directory).free < await reserved_bytes(db) + total_bytes + headroom:
        raise HTTPException(status_code=507, detail="Insufficient staging space on the cluster manager")
