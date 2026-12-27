"""Who may change an organization's roster, and which rows OrcaHub owns.

OrganizationService.user_has_access answers "may this user see the organization" and is true for a
tenant row too, so it must not gate roster changes. A roster is changed by whoever runs the
organization: an admin, its creator, or a partner row (services.cluster_parties.RUNNING_ROLES, the
same answer the party model reads), except a seller in a buyer's organization that has a cluster of
its own.

Partners do not decide about each other, or the newest one could put out whoever let them in. In an
organization OrcaHub synced only an Admin removes a partner: OrcaHub owns that roster, lets only a
platform admin do it, and the next sync would undo the change. Elsewhere the creator may too, and
anybody may leave. A change that is refused names the organizations and says who can make it.
"""

from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.db_models import Organization, OrganizationMember
from app.services.cluster_parties import RUNNING_ROLES, buyers_own_clusters, run_rosters

__all__ = [
    "KeptPartner", "kept_partner_refusal", "kept_partners", "refuse_a_kept_partner", "refuse_kept_partners",
    "user_runs_org", "user_runs_roster",
]


@dataclass(frozen=True)
class KeptPartner:
    """An organization whose partner row the caller may not change."""

    slug: str
    name: str
    synced: bool  # OrcaHub owns the roster


def kept_partner_refusal(member_email: str, kept: Iterable[KeptPartner]) -> str:
    """Why these partner rows stay, and who can change them."""
    kept = list(kept)
    synced = [row.name for row in kept if row.synced]
    other = [row.name for row in kept if not row.synced]
    parts = []
    if synced:
        parts.append(
            f"{member_email} runs {', '.join(synced)}, which OrcaHub manages. An Orcastra "
            "admin can remove them here, or a platform admin in OrcaHub."
        )
    if other:
        parts.append(
            f"{member_email} runs {', '.join(other)}. Only an Orcastra admin or the person who created the "
            "organization can change that."
        )
    return " ".join(parts)


async def user_runs_org(
    db: AsyncSession, org_id: int, user_email: str, user_role: str, *, cluster_id: Optional[str] = None
) -> bool:
    """Whether a user runs an organization: admin, its creator, or its partner row.

    The creator counts whatever its own row says: create_organization writes the creator's row with
    the legacy "member" role, so created_by is what makes it run the organization. A seller is the
    creator of a buyer's organization too, so with `cluster_id` it does not count for a cluster that
    is the buyer's own (cluster_parties.buyers_own_clusters).
    """
    if user_role == "admin":
        return True
    org = await db.get(Organization, org_id)
    if org is None:
        return False
    if org.created_by == user_email and (
        cluster_id is None or cluster_id not in (await buyers_own_clusters(db, user_email)).get(org_id, ())
    ):
        return True
    row = await db.execute(
        select(OrganizationMember.id).where(
            OrganizationMember.organization_id == org_id,
            OrganizationMember.user_email == user_email,
            OrganizationMember.role.in_(RUNNING_ROLES),
        )
    )
    return row.first() is not None


async def user_runs_roster(db: AsyncSession, org_id: int, user_email: str, user_role: str) -> bool:
    """Whether a user may change who is in an organization (cluster_parties.run_rosters)."""
    return user_role == "admin" or org_id in await run_rosters(db, user_email)


async def kept_partners(
    db: AsyncSession, caller_email: Any, member_email: str, org_ids: Iterable[int]
) -> Dict[int, KeptPartner]:
    """The organizations, among org_ids, where this caller, no Admin, may not change member_email's row."""
    wanted = sorted(set(org_ids))
    caller, member = (caller_email or "").strip().lower(), (member_email or "").strip().lower()
    if not wanted:
        return {}
    rows = (await db.execute(
        select(
            Organization.id, Organization.slug, Organization.name, Organization.source, Organization.api_key_id,
            Organization.created_by, OrganizationMember.role,
        )
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .where(func.lower(OrganizationMember.user_email) == member, OrganizationMember.organization_id.in_(wanted))
        .order_by(Organization.slug)
    )).all()
    kept: Dict[int, KeptPartner] = {}
    for org_id, slug, name, source, key_id, created_by, role in rows:
        synced = source == "orcahub" and key_id is not None
        creator = (created_by or "").lower()
        # The creator's own row says "member", and it runs the organization all the same.
        if role not in RUNNING_ROLES and (synced or creator != member):
            continue
        if synced or caller not in (creator, member):
            kept[org_id] = KeptPartner(slug=slug, name=name, synced=synced)
    return kept


def refuse_kept_partners(member_email: str, kept: Iterable[KeptPartner]) -> None:
    """Raise when a change would touch partner rows it may not: 409 where OrcaHub owns one, else 403."""
    kept = list(kept)
    if kept:
        raise HTTPException(
            status_code=(
                status.HTTP_409_CONFLICT if any(row.synced for row in kept) else status.HTTP_403_FORBIDDEN
            ),
            detail=kept_partner_refusal(member_email, kept),
        )


async def refuse_a_kept_partner(db: AsyncSession, caller_email: Any, member_email: str, org_id: int) -> None:
    """Raise, naming the organization, when this caller, no Admin, may not change member_email's row there."""
    refuse_kept_partners(member_email, (await kept_partners(db, caller_email, member_email, [org_id])).values())
