"""Where operators work: their place in organizations, and what of a removed operator has not ended.

Removing somebody from an organization is the shared endpoint (DELETE /organizations/{id}/members).
Adding is here, because that one only takes in members: an organization needs somebody who runs it, or
nobody can answer a request for its clusters.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, List, Optional, Set

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthenticatedUser
from app.core.database import get_db
from app.core.dependencies import check_read_only_mode, require_partner
from app.core.rbac import Role
from app.editions.mini.audit import security_event
from app.editions.mini.issued_certificates import Issued, end_issued, forget_holders, issued_beyond
from app.editions.mini.placement import end_certificates_others_hold, lock_operators, may_manage, role_of
from app.editions.mini.routers.operators import MAX_ID, get_operator
from app.models.db_models import Organization, OrganizationMember
from app.models.mini_identity_models import LocalIdentity
from app.models.schemas import NO_CONTROL_CHARACTERS
from app.routers.organizations import _guard_organization_write
from app.services import ended_access, member_removals
from app.services.cluster_parties import RUNNING_ROLES, run_rosters
from app.services.organization_roster import kept_partners, refuse_a_kept_partner, user_runs_roster
from app.services.organization_service import OrganizationService

router = APIRouter(prefix="/operators", tags=["Operators"])

OrganizationId = Annotated[int, Path(ge=1, le=MAX_ID)]


class PlaceRequest(BaseModel):
    role: str = Field(pattern="^(partner|tenant)$")
    # When they stop running the organization: also end the certificates they issued for its Tenants.
    end_issued_certificates: bool = False


class PlaceResponse(BaseModel):
    user_email: str
    organization_id: int
    role: str
    # Certificates that ended because their issuer, who holds the key, does not run this organization.
    certificates_ended: int = 0


class OrganizationMemberView(BaseModel):
    user_email: str
    display_name: Optional[str]
    # partner runs the organization; tenant is in it.
    role: str
    creator: bool
    # The operator behind the address. None when an integration or the API added one nobody signs in with.
    operator_uuid: Optional[str]
    operator_role: Optional[str]
    operator_status: Optional[str]
    # The caller may not read about this operator, so the fields above are empty whoever signs in.
    operator_hidden: bool = False
    # Whether the caller may remove them.
    removable: bool


class OrganizationClusterView(BaseModel):
    cluster_id: str
    kind: str  # registered | granted | bound


class OrganizationView(BaseModel):
    id: int
    name: str
    slug: str
    description: Optional[str]
    # Whether the caller decides who is in it and which clusters it has.
    manageable: bool
    members: List[OrganizationMemberView]
    clusters: List[OrganizationClusterView]


def _readable(operator: LocalIdentity, caller: str, organization_id: int, runs: Set[int]) -> bool:
    """Whether a Partner may read who signs in with an address: itself, and the Tenants of what it runs.
    Belonging to the same organization as an Administrator or another Partner is no reason to."""
    return operator.email == caller.lower() or (
        operator.role == "tenant" and (organization_id in runs or operator.owner_org_id in runs))


def _kind(registered_by: Optional[str], granted_by: Optional[str]) -> str:
    return "registered" if registered_by else "granted" if granted_by else "bound"


@router.get("/organizations", response_model=List[OrganizationView])
async def list_operator_organizations(user: AuthenticatedUser = Depends(require_partner()),
                                      db: AsyncSession = Depends(get_db)):
    """List organizations with their people and clusters.

    An Administrator sees all of them; a Partner the ones it created or belongs to.
    """
    admin = role_of(user) == Role.ADMIN
    runs = set() if admin else await run_rosters(db, user.email)
    organizations = await OrganizationService(db).list_organizations(
        user_email=user.email, user_role=role_of(user).value)
    emails = {member.user_email.lower() for org in organizations for member in org.members}
    emails |= {org.created_by.lower() for org in organizations if org.created_by}
    operators = {row.email: row for row in (await db.execute(
        select(LocalIdentity).where(LocalIdentity.email.in_(emails)))).scalars()} if emails else {}
    kept: dict[str, set[int]] = {}
    if runs:
        for email in emails:
            kept[email] = set(await kept_partners(db, user.email, email, runs))

    views = []
    for org in organizations:
        manageable = admin or org.id in runs
        creator = (org.created_by or "").lower()
        people = {member.user_email: member.role for member in org.members}
        joined = {address.lower() for address in people}
        if creator and creator not in joined and org.source != "orcahub":
            # They run it without a row too. Always listed: listing only the ones who sign in would tell
            # a Partner who does.
            people[creator] = "partner"
        members = []
        for address in sorted(people, key=str.lower):
            email = address.lower()
            operator = operators.get(email)
            hidden = not admin and (operator is None or not _readable(operator, user.email, org.id, runs))
            if hidden:
                operator = None
            members.append(OrganizationMemberView(
                user_email=address, display_name=operator.display_name if operator else None,
                role="partner" if email == creator or people[address] in RUNNING_ROLES else "tenant",
                creator=email == creator,
                operator_uuid=operator.uuid if operator else None, operator_role=operator.role if operator else None,
                operator_status=operator.status if operator else None,
                operator_hidden=hidden,
                removable=email in joined and (admin or (manageable and org.id not in kept.get(email, ()))),
            ))
        views.append(OrganizationView(
            id=org.id, name=org.name, slug=org.slug, description=org.description, manageable=manageable, members=members,
            clusters=[OrganizationClusterView(cluster_id=row.cluster_id, kind=_kind(row.registered_by, row.granted_by))
                      for row in sorted(org.clusters, key=lambda row: row.cluster_id)],
        ))
    return views


@router.get("/ended-access", response_model=List[ended_access.Entry])
async def list_ended_access(user: AuthenticatedUser = Depends(require_partner()), db: AsyncSession = Depends(get_db)):
    """List operators whose API keys or certificates have not all ended yet, newest first.

    An Administrator sees every organization; a Partner the ones it runs.
    """
    if role_of(user) == Role.ADMIN:
        return await ended_access.unfinished(db)
    return await ended_access.unfinished(db, await run_rosters(db, user.email))


class IssuedCertificateView(BaseModel):
    operator_email: str
    display_name: Optional[str]
    fingerprint: str
    not_after: Optional[datetime]
    # The caller signed in with it, so ending the others leaves this one.
    current: bool
    # False: only an Administrator can end it, because another organization manages this operator.
    manageable: bool


async def _runs_after(db: AsyncSession, email: str, organization_id: int) -> Set[int]:
    """What they run once they left that organization. Its creator runs it without a row too."""
    runs = set(await run_rosters(db, email))
    if organization_id in runs:
        organization = await db.get(Organization, organization_id)
        if organization is None or organization.source == "orcahub" or (organization.created_by or "").lower() != email:
            runs.discard(organization_id)
    return runs


@router.get("/issued-certificates", response_model=List[IssuedCertificateView])
async def list_issued_certificates(
    email: str = Query(max_length=320, pattern=NO_CONTROL_CHARACTERS), role: Optional[str] = Query(default=None, pattern="^(partner|tenant)$"),
    organization_id: Optional[int] = Query(default=None, ge=1, le=MAX_ID),
    user: AuthenticatedUser = Depends(require_partner()), db: AsyncSession = Depends(get_db),
):
    """List the active certificates somebody issued for other operators and could not issue any more.

    Read before taking access away: with the organization they would leave, or else with the `role` they
    would have (none when they are revoked or deleted). An Administrator may ask about anybody. A Partner
    may ask about a member of an organization it runs or a Tenant it manages, and hears nothing otherwise.
    """
    admin = role_of(user) == Role.ADMIN
    if not admin and not await _works_with(db, user, email, organization_id):
        return []
    if organization_id is not None:
        issued = await _issued_when_leaving(db, user, email, organization_id)
    else:
        issued = await issued_beyond(db, user, email, role=role, runs=await run_rosters(db, email.strip().lower()))
    return [IssuedCertificateView(
        operator_email=row.holder.email, display_name=row.holder.display_name, fingerprint=row.certificate.fingerprint,
        not_after=row.certificate.not_after, current=row.current, manageable=row.manageable,
    ) for row in issued if row.manageable or (
        row.holder.role == "tenant" and organization_id and await _is_member(db, row.holder.email, organization_id))]


async def _is_member(db: AsyncSession, email: str, organization_id: int) -> bool:
    return (await db.execute(select(OrganizationMember.id).where(
        OrganizationMember.organization_id == organization_id,
        func.lower(OrganizationMember.user_email) == email.strip().lower()))).first() is not None


async def _works_with(db: AsyncSession, user: AuthenticatedUser, email: str, organization_id: Optional[int]) -> bool:
    if organization_id is not None:
        return organization_id in await run_rosters(db, user.email) and await _is_member(db, email, organization_id)
    operator = (await db.execute(select(LocalIdentity).where(LocalIdentity.email == email.strip().lower()))).scalar_one_or_none()
    return operator is not None and await may_manage(db, user, operator)


@router.delete("/organizations/{organization_id}/members/{member_email}", status_code=status.HTTP_204_NO_CONTENT,
               dependencies=[Depends(check_read_only_mode)])
async def take_member_out(organization_id: OrganizationId, member_email: str, end_issued_certificates: bool = False,
                          user: AuthenticatedUser = Depends(require_partner()), db: AsyncSession = Depends(get_db)):
    """Remove somebody from an organization, as DELETE /organizations/{id}/members does, and with
    `end_issued_certificates` also end the certificates they issued for its Tenants, in the same change."""
    role = role_of(user).value

    async def refuse_a_stranger() -> None:
        if not await user_runs_roster(db, organization_id, user.email, role):
            raise HTTPException(status.HTTP_403_FORBIDDEN, detail="No access to this organization")

    # Also before the locks, whose refusal would tell a stranger that a cluster is being migrated.
    await refuse_a_stranger()
    # important: the clusters before the operators, as everywhere, and only once. A write on a slow cluster
    # holds its lock for minutes, and waiting for it with the operators held would hold up every Revoke. So
    # this does not call the shared route, which takes the clusters again and may find one that is new.
    async with _guard_organization_write(db, organization_id):
        await lock_operators(db, user)
        await member_removals.hold_rosters(db, [organization_id])
        await refuse_a_stranger()
        if not await _is_member(db, member_email, organization_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Member not found")
        if role != Role.ADMIN.value:
            await refuse_a_kept_partner(db, user.email, member_email, organization_id)
        member = member_email.strip().lower()
        issued = await _issued_when_leaving(db, user, member, organization_id)
        summary = await end_issued(db, issued, issuer=member, end=end_issued_certificates)
        if summary and summary["issued_certificates"]["left"]:
            await security_event("identity.certificates_left", target_type="organization", target_id=str(organization_id),
                                 organization_id=organization_id, severity="high", details={"member": member, **summary},
                                 session=db)
        await OrganizationService(db).remove_member(organization_id, member_email, removed_by=user.email)
    forget_holders(issued)


async def _issued_when_leaving(db: AsyncSession, user: AuthenticatedUser, email: str, organization_id: int) -> List[Issued]:
    email = email.strip().lower()
    role = (await db.execute(select(LocalIdentity.role).where(
        LocalIdentity.email == email, LocalIdentity.status == "active"))).scalar_one_or_none()
    return await issued_beyond(db, user, email, role=role, runs=await _runs_after(db, email, organization_id))


@router.put("/{uuid}/organizations/{organization_id}", response_model=PlaceResponse,
            dependencies=[Depends(check_read_only_mode)])
async def place_operator(uuid: str, organization_id: OrganizationId, body: PlaceRequest,
                         user: AuthenticatedUser = Depends(require_partner()), db: AsyncSession = Depends(get_db)):
    """Add an operator to an organization, or change what they are there.

    An Administrator places anybody; only an operator whose own role is Partner or Administrator can run
    an organization (409). A Partner adds the Tenants it manages, to an organization it runs.
    """
    admin = role_of(user) == Role.ADMIN
    async with _guard_organization_write(db, organization_id):
        # The operator's role may not change between this check and the row it allows.
        await lock_operators(db, user)
        await member_removals.hold_rosters(db, [organization_id])
        identity = await get_operator(db, uuid)
        if not await may_manage(db, user, identity):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Operator not found")
        if not admin:
            if body.role != "tenant":
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Only an Administrator makes somebody run an organization")
            if organization_id not in await run_rosters(db, user.email):
                raise HTTPException(status.HTTP_403_FORBIDDEN, detail="You do not run that organization")
            await refuse_a_kept_partner(db, user.email, identity.email, organization_id)
        if identity.status == "deleted":
            raise HTTPException(status.HTTP_409_CONFLICT, detail="Restore the operator before changing it")
        if body.role == "partner" and identity.role == "tenant":
            raise HTTPException(status.HTTP_409_CONFLICT,
                                detail="A Tenant cannot run an organization. Make the operator a Partner first.")
        organization = await db.get(Organization, organization_id)
        if organization is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Organization not found")
        if not organization.is_active:
            raise HTTPException(status.HTTP_409_CONFLICT, detail="That organization is not active")
        if body.role == "tenant" and (organization.created_by or "").lower() == identity.email:
            raise HTTPException(status.HTTP_409_CONFLICT,
                                detail="They created this organization and run it either way. Revoke the operator to take that away.")

        # An integration may have written the address in another spelling, also next to this one.
        rows = (await db.execute(select(OrganizationMember).where(
            OrganizationMember.organization_id == organization_id,
            func.lower(OrganizationMember.user_email) == identity.email,
        ).order_by(OrganizationMember.id).execution_options(populate_existing=True))).scalars().all()
        ran = [row for row in rows if row.role in RUNNING_ROLES]
        previous = ran[0].role if ran else rows[0].role if rows else None
        exact = any(row.user_email == identity.email for row in rows)
        if exact and all(row.role == body.role for row in rows):
            return PlaceResponse(user_email=identity.email, organization_id=organization_id, role=body.role)
        ended = 0
        if not exact:
            ended = await end_certificates_others_hold(db, identity, organization_id)
        if not rows:
            db.add(OrganizationMember(organization_id=organization_id, user_email=identity.email, role=body.role,
                                      invited_by=user.email))
        elif not exact:
            rows[0].user_email = identity.email
        stops_running = bool(ran) and body.role not in RUNNING_ROLES
        if stops_running:
            since = min((row.joined_at for row in ran if row.joined_at), default=None)
            await ended_access.record(db, [(organization_id, identity.email, since)], by=user.email)
        for row in rows:
            row.role = body.role
        details = {"member": identity.email, "role": body.role}
        issued: List[Issued] = []
        if stops_running:
            issued = await _issued_when_leaving(db, user, identity.email, organization_id)
            details |= await end_issued(db, issued, issuer=identity.email, end=body.end_issued_certificates)
        if previous is not None:
            details["previous_role"] = previous
        await security_event(
            "organization.member.add" if previous is None else "organization.member.role",
            target_type="organization", target_id=str(organization_id), organization_id=organization_id,
            details=details, session=db,
        )
        await db.commit()
    forget_holders(issued)
    if stops_running:
        ended_access.kick()
    return PlaceResponse(user_email=identity.email, organization_id=organization_id, role=body.role, certificates_ended=ended)
