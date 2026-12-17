"""Each account's sign-in history: one row per sign-in, read back by the account itself.

The frontend reports an identity-provider sign-in once, from the OAuth callback, with the access
token it was just given (frontend/src/lib/sign-in-report.ts). The row id is derived from the token's
session, so a report sent twice, raced across workers or replayed adds nothing. An Administrator
reads only the latest time per address (User Groups). Rows older than
ACCOUNT_SIGN_IN_RETENTION_DAYS are pruned daily by every worker under one advisory lock.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.account_models import AccountSignIn

logger = logging.getLogger(__name__)

# Fixed forever: changing it would let one session be recorded twice across an upgrade.
_ID_NAMESPACE = uuid.UUID("7c0f6b3e-2d4a-5e8f-9b1c-0a6d3e5f7b21")
_PRUNE_LOCK = (20330, 21580)
_FIRST_PRUNE_DELAY_S = 600.0
_PRUNE_INTERVAL_S = 24 * 3600.0
_PRUNE_JITTER_S = 1800.0
_PRUNE_BATCH = 5000
MAX_HISTORY = 100

_task: Optional[asyncio.Task] = None


@dataclass(frozen=True)
class SignInClient:
    """Where a sign-in came from, as far as this server can vouch for it."""

    ip: Optional[str]
    ip_source: Optional[str]
    user_agent: Optional[str]


def client_from(ip: Optional[str], ip_source: Optional[str], user_agent: Optional[str]) -> SignInClient:
    """The address only when a trusted proxy named it.

    important: a sign-in is reported by the frontend server, so the peer address ("direct") is that
    container, never the person. Keeping it would show every account the same private address.
    """
    trusted = bool(ip) and bool(ip_source) and ip_source != "direct"
    agent = "".join(ch for ch in (user_agent or "") if ch.isprintable()).strip()[:256]
    return SignInClient(
        ip=str(ip)[:45] if trusted else None,
        ip_source=str(ip_source)[:32] if trusted else None,
        user_agent=agent or None,
    )


def session_key(claims: Mapping[str, Any], token: str) -> str:
    """What makes one sign-in: the IdP session, else the moment of authentication, else the token.

    sid and auth_time stay the same in every token a session is refreshed into, so a report sent
    with a refreshed token lands on the same row; jti and the token itself change on each grant and
    are only the last resort.
    """
    sid = claims.get("sid")
    if isinstance(sid, str) and sid.strip():
        return f"sid:{sid.strip()[:255]}"
    if epoch(claims.get("auth_time")) is not None:
        return f"auth_time:{int(claims['auth_time'])}"
    jti = claims.get("jti")
    if isinstance(jti, str) and jti.strip():
        return f"jti:{jti.strip()[:255]}"
    return "token:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


def sign_in_id(issuer: str, subject: str, key: str) -> str:
    return str(uuid.uuid5(_ID_NAMESPACE, f"{issuer}\n{subject}\n{key}"))


def epoch(value: Any) -> Optional[datetime]:
    """A JWT NumericDate as an aware datetime; None for anything that is not one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


async def record(
    db: AsyncSession,
    *,
    row_id: str,
    issuer: str,
    subject: str,
    email: str,
    signed_in_at: datetime,
    client: SignInClient,
    method: str = "identity_provider",
) -> bool:
    """Store one sign-in. False when this sign-in was already recorded (a repeat is not an error)."""
    if await db.get(AccountSignIn, row_id) is not None:
        return False
    try:
        async with db.begin_nested():
            db.add(
                AccountSignIn(
                    id=row_id,
                    issuer=issuer[:512],
                    subject=subject[:255],
                    email=email[:320],
                    method=method,
                    signed_in_at=signed_in_at,
                    recorded_at=datetime.now(timezone.utc),
                    client_ip=client.ip,
                    ip_source=client.ip_source,
                    user_agent=client.user_agent,
                )
            )
    except IntegrityError:
        # Another worker stored the same sign-in between the read above and this insert.
        await db.commit()
        return False
    await db.commit()
    return True


async def history(db: AsyncSession, *, issuer: str, subject: str, limit: int) -> List[AccountSignIn]:
    """The account's own sign-ins, newest first.

    important: keyed by (issuer, subject), not email. An address an Administrator re-binds to a
    new identity-provider account must not hand that account the previous person's history.
    """
    days = int(get_settings().account_sign_in_retention_days)
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = await db.execute(
        select(AccountSignIn)
        .where(
            AccountSignIn.issuer == issuer,
            AccountSignIn.subject == subject,
            AccountSignIn.signed_in_at >= since,
        )
        .order_by(AccountSignIn.signed_in_at.desc(), AccountSignIn.recorded_at.desc())
        .limit(max(1, min(int(limit), MAX_HISTORY)))
    )
    return list(rows.scalars().all())


async def latest_by_email(db: AsyncSession, emails: Iterable[str]) -> Dict[str, datetime]:
    """The newest sign-in time per address, compared case-insensitively, in one query."""
    keys = sorted({(e or "").strip().lower() for e in emails if (e or "").strip()})
    if not keys:
        return {}
    email_key = func.lower(AccountSignIn.email)
    rows = await db.execute(
        select(email_key, func.max(AccountSignIn.signed_in_at))
        .where(email_key.in_(keys))
        .group_by(email_key)
    )
    return {str(key): aware(ts) for key, ts in rows.all() if ts is not None}


def aware(value: datetime) -> datetime:
    # SQLite hands back naive datetimes; Postgres keeps the zone.
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def prune_once(session_maker: Callable[[], Any]) -> Optional[int]:
    """Delete sign-ins past retention, in batches. None when another worker holds the lock."""
    days = int(get_settings().account_sign_in_retention_days)
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    removed = 0
    while True:
        async with session_maker() as db:
            locked = await db.execute(
                text("SELECT pg_try_advisory_xact_lock(:classid, :objid)"),
                {"classid": _PRUNE_LOCK[0], "objid": _PRUNE_LOCK[1]},
            )
            if not bool(locked.scalar()):
                await db.rollback()
                return None if removed == 0 else removed
            batch = (
                select(AccountSignIn.id)
                .where(AccountSignIn.signed_in_at < cutoff)
                .limit(_PRUNE_BATCH)
                .scalar_subquery()
            )
            result = await db.execute(delete(AccountSignIn).where(AccountSignIn.id.in_(batch)))
            await db.commit()
        count = int(result.rowcount or 0)
        removed += count
        if count < _PRUNE_BATCH:
            break
    if removed:
        logger.info("Account sign-in history pruned: %d rows older than %d days", removed, days)
    return removed


async def _prune_loop(session_maker: Callable[[], Any]) -> None:
    await asyncio.sleep(_FIRST_PRUNE_DELAY_S)
    while True:
        try:
            await prune_once(session_maker)
        except asyncio.CancelledError:
            break
        except Exception:  # noqa: BLE001 - one failed pass must not end the loop
            logger.error("Account sign-in prune pass failed", exc_info=True)
        try:
            await asyncio.sleep(_PRUNE_INTERVAL_S + random.uniform(0, _PRUNE_JITTER_S))
        except asyncio.CancelledError:
            break


def start_prune_loop(session_maker: Callable[[], Any]) -> None:
    global _task
    if _task is not None and not _task.done():
        return
    _task = asyncio.create_task(_prune_loop(session_maker), name="account-sign-in-prune")


def stop_prune_loop() -> None:
    global _task
    if _task is not None and not _task.done():
        _task.cancel()
    _task = None
