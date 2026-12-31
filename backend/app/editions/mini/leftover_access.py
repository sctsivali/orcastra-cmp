"""What still works of operators whose access ended before 1.1.0.

Since 1.1.0 a revoke or a delete also ends the API keys and cluster certificates the operator made
(operator_endings.py). Whoever lost their access before that kept them. An integration may depend on one,
so nothing here ends by itself: Host Health and `orcastra status` name what is left, and somebody with
root on the host ends it (cli.py, `revoked-access`).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, List, NamedTuple, Optional

from fastapi import HTTPException
from sqlalchemy import func, select

from app.core.api_key_expiry import is_expired
from app.core.database import async_session_maker
from app.editions.mini import identities
from app.editions.mini.audit import security_event
from app.editions.mini.issued_certificates import end_issued, forget_holders, issued_beyond
from app.editions.mini.operator_endings import Ending
from app.editions.mini.placement import lock_operators
from app.models.access_ending_models import DONE, AccessEnding
from app.models.mini_identity_models import AuditLogEntry, LocalIdentity
from app.services import ended_access

BY = "host-recovery"


class Refused(ValueError):
    """Nothing was changed. The text says why."""


@dataclass(frozen=True)
class LeftOver:
    email: str
    # revoked or deleted
    status: str
    # By name. Never an id or a secret.
    keys: List[str]
    certificates: List[str]
    # Operators who sign in with a certificate this person issued, and so was handed the key of.
    issued: List[str]


class Found(NamedTuple):
    operators: List[LeftOver]
    # False when a record could not be read. It could be theirs.
    complete: bool


def _plural(number: int, one: str) -> str:
    return f"{number} {one}{'' if number == 1 else 's'}"


def _readable(name: Any) -> str:
    """A name somebody else chose, for root's terminal: no escape sequence and no line of its own."""
    return "".join(c if c.isprintable() else "?" for c in str(name))


def summary(found: Found) -> Optional[str]:
    """One line about the keys and certificates that act without a sign-in, or None."""
    with_some = [one for one in found.operators if one.keys or one.certificates]
    keys, certificates = sum(len(one.keys) for one in with_some), sum(len(one.certificates) for one in with_some)
    parts = [_plural(keys, "API key")] if keys else []
    parts += [_plural(certificates, "cluster certificate")] if certificates else []
    if not parts:
        return None
    states = " or ".join(state for state in ("revoked", "deleted") if any(one.status == state for one in with_some))
    verb = "works" if keys + certificates == 1 else "work"
    return f"{' and '.join(parts)} of {_plural(len(with_some), f'{states} operator')} still {verb}"


async def _choice_was_made(db: Any, person: LocalIdentity) -> bool:
    """Whether the change that ended their access already asked about the certificates they issued."""
    details = (await db.execute(
        select(AuditLogEntry.details)
        .where(AuditLogEntry.target_id == person.uuid, AuditLogEntry.action.in_(("identity.revoke", "identity.delete")))
        .order_by(AuditLogEntry.id.desc()).limit(1)
    )).scalar_one_or_none()
    return "issued_certificates" in (details or {})


async def find() -> Found:
    """Raises when the key store does not answer."""
    async with async_session_maker() as db:
        under_way = select(AccessEnding.user_email).where(
            AccessEnding.organization_id.is_(None), AccessEnding.member_since.is_(None), AccessEnding.state != DONE)
        gone = (await db.execute(
            select(LocalIdentity)
            .where(LocalIdentity.status != "active", func.lower(LocalIdentity.email).not_in(under_way))
            .order_by(LocalIdentity.email)
        )).scalars().all()
        if not gone:
            return Found([], True)
        issued = {
            person.id: sorted({row.holder.email for row in await issued_beyond(db, None, person.email, role=None)})
            for person in gone if not await _choice_was_made(db, person)
        }
    stores = await asyncio.to_thread(ended_access._read_stores)
    now, operators = datetime.now(timezone.utc), []
    for person in gone:
        email = person.email.lower()
        operators.append(LeftOver(
            email=email, status=person.status, issued=issued.get(person.id, []),
            keys=sorted(_readable(key.get("name") or key.get("app_name") or key.get("id"))
                        for key in stores.keys if ended_access._in_use_by(key, email)),
            certificates=sorted(_readable(f"{row.get('name') or row.get('id')} (cluster {row.get('node')})")
                                for row in stores.certificates
                                if ended_access._same(row.get("owner_email"), email)
                                and not is_expired(row.get("expires_at"), now)),
        ))
    return Found([one for one in operators if one.keys or one.certificates or one.issued], stores.complete)


async def end(email: str, *, issued_certificates: bool = False) -> int:
    """End what this operator made. The backend does it within a minute, and asks a cluster that does not
    answer again until it does. Returns how many sign-in certificates ended, which happens right away.

    `issued_certificates`: also the certificates they issued for others. Whoever has no other one cannot
    sign in until they get a new one, so it is asked for by name.
    """
    async with async_session_maker() as db:
        await lock_operators(db)
        person = (await db.execute(
            select(LocalIdentity).where(func.lower(LocalIdentity.email) == email.strip().lower())
        )).scalar_one_or_none()
        if person is None:
            raise Refused(f"There is no operator with the address {email}.")
        if person.status == "active":
            raise Refused(f"{person.email} can still sign in. Revoke them on the Operators page, which ends what they made.")
        ending = await Ending.hold(db, person.email, by=BY, role=None)
        await ending.record(db)
        await db.flush()
        issued = await issued_beyond(db, None, person.email, role=None) if issued_certificates else []
        try:
            record = await end_issued(db, issued, issuer=person.email, end=True)
        except HTTPException as refused:
            await db.rollback()
            raise Refused(str(refused.detail)) from None
        await security_event("identity.end_access", target_type="identity", target_id=person.uuid, severity="high",
                             actor_user_id=BY, details={"email": person.email, **record}, session=db)
        await db.commit()
        identities.forget(person.uuid)
        forget_holders(issued)
        ending.announce()
    return record.get("issued_certificates", {}).get("ended", 0)
