"""The sign-in certificates an operator issued for others.

Whoever issues a certificate is handed its key once, and nothing takes the key back. Once their own
access ends they could still sign in as the operator they issued it for, so the change that ends it also
ends those certificates, unless the caller decides to leave them.
"""

from __future__ import annotations

import base64
from typing import Any, Collection, Dict, List, NamedTuple, Optional

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select

from app.core.auth import AuthenticatedUser
from app.editions.mini import identities
from app.editions.mini.audit import security_event
from app.editions.mini.client_cert import now_utc
from app.editions.mini.placement import (
    ISSUES, foreign_footprint, issuers, may_manage, named_by_the_first_release, usable_admins,
)
from app.models.mini_identity_models import AuditLogEntry, LocalIdentity, LocalIdentityCertificate


class Issued(NamedTuple):
    certificate: LocalIdentityCertificate
    holder: LocalIdentity
    # The caller signed in with it.
    current: bool
    # The caller manages the operator who uses it. What they do not manage they cannot end either.
    manageable: bool


def _signed_in_with(user: Optional[AuthenticatedUser]) -> Optional[str]:
    if user is None:
        return None
    thumbprint = ((user.raw_claims or {}).get("cnf") or {}).get("x5t#S256") or ""
    return base64.urlsafe_b64decode(thumbprint + "=" * (-len(thumbprint) % 4)).hex()


async def _could_issue(db: Any, holder: LocalIdentity, role: Optional[str], runs: Collection[int]) -> bool:
    """Whether somebody with this role, who runs these organizations, may issue for that operator anyway."""
    if role == "admin":
        return True
    return (role == "partner" and holder.role == "tenant" and holder.owner_org_id in runs
            and not await foreign_footprint(db, holder.email, set(runs)))


async def issued_beyond(db: Any, user: Optional[AuthenticatedUser], issuer: str, *, role: Optional[str],
                        runs: Collection[int] = ()) -> List[Issued]:
    """The active certificates this address issued for others and could not issue once it has `role` and
    runs `runs`. `role` None: it cannot sign in at all. `user` None: somebody with root on the host, who
    manages everybody."""
    issuer = issuer.strip().lower()
    named = select(AuditLogEntry.target_id).where(
        AuditLogEntry.action.in_(ISSUES), func.lower(AuditLogEntry.actor_email) == issuer)
    first = {fingerprint for fingerprint, by in (await named_by_the_first_release(db)).items() if by == issuer}
    owners = select(LocalIdentityCertificate.identity_id).where(LocalIdentityCertificate.fingerprint.in_(first))
    holders = (await db.execute(select(LocalIdentity).where(
        or_(LocalIdentity.uuid.in_(named), LocalIdentity.id.in_(owners), func.lower(LocalIdentity.issued_by) == issuer),
        LocalIdentity.email != issuer,
    ).order_by(LocalIdentity.email))).scalars().all()
    own = _signed_in_with(user)
    found: List[Issued] = []
    for holder in holders:
        if await _could_issue(db, holder, role, runs):
            continue
        theirs = [fingerprint for fingerprint, by in (await issuers(db, holder)).items() if by == issuer]
        if theirs:
            manageable = user is None or await may_manage(db, user, holder)
            found += [Issued(row, holder, row.fingerprint == own, manageable) for row in (await db.execute(
                select(LocalIdentityCertificate).where(LocalIdentityCertificate.fingerprint.in_(theirs))
                .order_by(LocalIdentityCertificate.id))).scalars()]
    return found


async def end_issued(db: Any, issued: List[Issued], *, issuer: str, end: bool) -> Dict[str, Dict[str, int]]:
    """End them if `end`, in the caller's transaction. Returns what the audit row of the change adds: how
    many ended and how many were left, or nothing when there were none.

    Two are always left, and the page says so: the certificate the caller signed in with, because they
    would be signed out in the middle of the change, and those of operators the caller does not manage.
    """
    ending = [row for row in issued if end and row.manageable and not row.current]
    for certificate, holder, *_ in ending:
        certificate.status, certificate.revoked_at = "revoked", now_utc()
        await security_event("identity.certificate_revoke", target_type="identity", target_id=holder.uuid, severity="high",
                             details={"email": holder.email, "fingerprint": certificate.fingerprint, "issued_by": issuer},
                             session=db)
    if any(row.holder.role == "admin" for row in ending):
        await db.flush()
        if await usable_admins(db) == 0:
            raise HTTPException(status.HTTP_409_CONFLICT, detail=(
                "No Administrator could sign in after this: the only certificate left is one they issued. "
                "Issue that Administrator another certificate first, or leave those certificates active."))
    return {"issued_certificates": {"ended": len(ending), "left": len(issued) - len(ending)}} if issued else {}


def forget_holders(issued: List[Issued]) -> None:
    """After the commit: the next request of each holder reads its certificates again."""
    for row in issued:
        identities.forget(row.holder.uuid)
