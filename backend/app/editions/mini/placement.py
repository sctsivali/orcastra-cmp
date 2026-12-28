"""Who joins an organization, and whose certificate must not come along.

The person who issues a certificate also holds its key. That is no more than they could do anyway while
the operator stays in organizations they run. Taken into another one, the operator would carry the
issuer in, so such a certificate ends first and an Administrator, or whoever runs both, issues a new one.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Set

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select, update

from app.core.auth import AuthenticatedUser
from app.core.rbac import Role, get_highest_role, resolve_roles
from app.editions.mini import identities, tokens
from app.editions.mini.audit import security_event
from app.editions.mini.client_cert import now_utc
from app.editions.mini.verifier import session_refusal, unauthorized
from app.models.db_models import Organization, OrganizationCluster, OrganizationMember
from app.models.mini_identity_models import AuditLogEntry, LocalIdentity, LocalIdentityCertificate
from app.services.cluster_parties import run_rosters
from app.services.member_removals import hold_rosters

ISSUES = ("identity.issue", "identity.certificate_issue")


def role_of(user: AuthenticatedUser) -> Role:
    return get_highest_role(resolve_roles(user))


async def lock_operators(db: Any, caller: Optional[AuthenticatedUser] = None) -> None:
    """Serialise changes to operators until the transaction ends, so two at once cannot both pass the
    last-Administrator check. Take it before reading the operator a check is about.

    important: pass the `caller` of a request. Its session was accepted when the request began, and
    somebody revoked or lowered while it waited here, or while Vault signed, must not finish it.
    """
    await identities.hold_operators(db)
    if caller is None:
        return
    claims = caller.raw_claims or {}
    bound = claims.get("iss") == tokens.ISSUER and isinstance(claims.get("cnf"), dict)
    refusal = session_refusal(await identities.snapshot_in(db, claims.get("sub", "")), claims, None) if bound else "session_unbound"
    if refusal is not None:
        raise unauthorized(f"Session refused: {refusal}")


async def may_manage(db: Any, user: AuthenticatedUser, identity: LocalIdentity) -> bool:
    role = role_of(user)
    if role == Role.ADMIN:
        return True
    if role != Role.PARTNER or identity.role != "tenant" or identity.owner_org_id is None:
        return False
    return identity.owner_org_id in await run_rosters(db, user.email)


async def foreign_footprint(db: Any, email: str, own_orgs: Set[int]) -> bool:
    """Whether the address already grants access outside the caller's organizations.

    Access is keyed by email, so whoever holds a certificate for an address inherits every row
    that names it. A Partner may not mint one for an address another organization already
    trusts (a membership, an organization or a cluster registration it holds).
    """
    e = email.lower()
    member = select(OrganizationMember.id).where(func.lower(OrganizationMember.user_email) == e)
    if own_orgs:
        member = member.where(OrganizationMember.organization_id.not_in(own_orgs))
    probes = (
        member,
        select(Organization.id).where(func.lower(Organization.created_by) == e),
        select(OrganizationCluster.id).where(or_(func.lower(OrganizationCluster.registered_by) == e,
                                                 func.lower(OrganizationCluster.granted_by) == e)),
    )
    for probe in probes:
        if (await db.execute(probe.limit(1))).first() is not None:
            return True
    return False


async def usable_admins(db: Any, excluding_id: Optional[int] = None) -> int:
    now = now_utc()
    query = select(func.count(func.distinct(LocalIdentity.id))).select_from(LocalIdentity).join(
        LocalIdentityCertificate, LocalIdentityCertificate.identity_id == LocalIdentity.id
    ).where(
        LocalIdentity.role == "admin", LocalIdentity.status == "active", LocalIdentityCertificate.status == "active",
        or_(LocalIdentityCertificate.not_after.is_(None), LocalIdentityCertificate.not_after > now),
    )
    if excluding_id is not None:
        query = query.where(LocalIdentity.id != excluding_id)
    return (await db.execute(query)).scalar_one()


def revoke_all(identity: LocalIdentity, moment: Any) -> Any:
    return update(LocalIdentityCertificate).where(
        LocalIdentityCertificate.identity_id == identity.id, LocalIdentityCertificate.status == "active"
    ).values(status="revoked", revoked_at=moment)


async def named_by_the_first_release(db: Any, identity_id: Optional[int] = None) -> Dict[str, str]:
    """Who issued a certificate, by its fingerprint, from the audit rows of Mini 1.0.0-RC1.

    There an operator was one certificate: the row's target is the new one's fingerprint, and issued_by
    in its details is the fingerprint the issuer signed in with.
    """
    known = select(LocalIdentityCertificate.fingerprint)
    if identity_id is not None:
        known = known.where(LocalIdentityCertificate.identity_id == identity_id)
    rows = {target: str((details or {}).get("issued_by") or "").strip().lower() for target, details in (await db.execute(
        select(AuditLogEntry.target_id, AuditLogEntry.details).where(
            AuditLogEntry.action == "identity.issue", AuditLogEntry.target_id.in_(known)))).all()}
    if not rows:
        return {}
    holders = dict((await db.execute(select(LocalIdentityCertificate.fingerprint, LocalIdentity.email).join(
        LocalIdentity, LocalIdentity.id == LocalIdentityCertificate.identity_id).where(
        LocalIdentityCertificate.fingerprint.in_(set(rows.values()))))).all())
    return {target: holders.get(by, by) for target, by in rows.items() if by in holders or "@" in by}


async def issuers(db: Any, identity: LocalIdentity) -> Dict[str, Optional[str]]:
    """Who issued each active certificate, by fingerprint. None when nobody can be named any more.

    A renewal counts as issued by whoever issued the first one: they hold that key, so they could have
    renewed it themselves. The certificate rows do not say who that was, the audit log does. Where its
    retention took that row away, the operator still names who issued the very first certificate.
    """
    certificates = {row.id: row for row in (await db.execute(select(LocalIdentityCertificate).where(
        LocalIdentityCertificate.identity_id == identity.id).execution_options(populate_existing=True))).scalars()}
    records = (await db.execute(select(AuditLogEntry.actor_email, AuditLogEntry.details).where(
        AuditLogEntry.action.in_(ISSUES), AuditLogEntry.target_id == identity.uuid))).all()
    issued_by = {(details or {}).get("fingerprint"): (actor or "").strip().lower() or None for actor, details in records}
    issued_by.update(await named_by_the_first_release(db, identity.id))
    if certificates:
        issued_by.setdefault(certificates[min(certificates)].fingerprint, (identity.issued_by or "").strip().lower() or None)
    issuers = {}
    for certificate in certificates.values():
        if certificate.status != "active":
            continue
        first, seen = certificate, {certificate.id}
        while first.renewed_from_id in certificates and first.renewed_from_id not in seen:
            first = certificates[first.renewed_from_id]
            seen.add(first.id)
        issuers[certificate.fingerprint] = issued_by.get(first.fingerprint)
    return issuers


async def _may_come_along(db: Any, identity: LocalIdentity, issuer: Optional[str], organization_id: int) -> bool:
    if issuer is None:
        return False
    if issuer == identity.email:
        return True
    # Somebody revoked or lowered keeps the row in an organization they ran, and it gives them nothing.
    role = (await db.execute(select(LocalIdentity.role).where(
        func.lower(LocalIdentity.email) == issuer, LocalIdentity.status == "active"))).scalar_one_or_none()
    return role == "admin" or (role == "partner" and organization_id in await run_rosters(db, issuer))


async def end_certificates_others_hold(db: Any, identity: LocalIdentity, organization_id: int) -> int:
    """Revoke the certificates whose issuer would reach this organization only by signing in as the
    Tenant who is about to join it. Returns how many. The caller commits it with the new place."""
    if identity.role != "tenant":
        return 0
    # Access is read by the exact address: a row in another spelling has given them nothing yet.
    joined = (await db.execute(select(OrganizationMember.id).where(
        OrganizationMember.organization_id == organization_id,
        OrganizationMember.user_email == identity.email))).first()
    if joined is not None:
        return 0
    theirs = [fingerprint for fingerprint, issuer in (await issuers(db, identity)).items()
              if not await _may_come_along(db, identity, issuer, organization_id)]
    for fingerprint in theirs:
        await db.execute(update(LocalIdentityCertificate).where(LocalIdentityCertificate.fingerprint == fingerprint)
                         .values(status="revoked", revoked_at=now_utc()))
        await security_event("identity.certificate_revoke", target_type="identity", target_id=identity.uuid, severity="high",
                             details={"email": identity.email, "fingerprint": fingerprint, "joins_organization": organization_id},
                             session=db)
    if theirs:
        identities.forget(identity.uuid)
    return len(theirs)


async def admit_member(db: Any, user: AuthenticatedUser, organization_id: int, address: str) -> None:
    """The rule for the shared "add a member" route, which takes any address.

    A Partner names only the Tenants it manages: another address could belong to somebody else's
    operator, whom that route would let it look up and whose own Partner it would lock out.
    """
    await lock_operators(db, user)
    # Who runs the organization may be changing right now, so it is read under the roster's lock.
    await hold_rosters(db, [organization_id])
    identity = (await db.execute(select(LocalIdentity).where(
        func.lower(LocalIdentity.email) == address.strip().lower()).execution_options(populate_existing=True))).scalar_one_or_none()
    if role_of(user) != Role.ADMIN and organization_id not in await run_rosters(db, user.email):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="No access to this organization")
    if role_of(user) != Role.ADMIN and (identity is None or not await may_manage(db, user, identity)):
        raise HTTPException(status.HTTP_404_NOT_FOUND,
                            detail="You manage no operator with that address. Issue a certificate for it first.")
    if identity is None:
        return
    if identity.status == "deleted":
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Restore the operator before changing it")
    if address != identity.email:
        # Access is read by the exact address, so another spelling would be a member who reaches nothing.
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Write the address as {identity.email}")
    await end_certificates_others_hold(db, identity, organization_id)
