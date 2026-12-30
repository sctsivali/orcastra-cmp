"""End a purchase on one cluster by an Administrator's hand.

OrcaHub ends a sale by revoking what it provisioned. When that never arrives (its owner key is gone,
the organization belongs to another integration now) the purchase looks like it runs for ever: the
buyer keeps its access and everybody else's keys stay narrowed on the cluster. This removes the
access the purchase gives there, the same rows a revoke removes, and nothing else: no instance,
project or volume is touched, another cluster's purchase stays, and the binding stays as the record
of the sale. Selling to the organization again brings it back.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional, Set

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sale_term import purchase_states
from app.services.cluster_bind_preview import _held_whole_by, _holder_rows, _Rollback, _runners


@dataclass
class PurchaseEnd:
    """What ending the purchase removes, or removed."""

    cluster_id: str
    organization_id: int
    phase: str
    access_ends_at: Optional[datetime] = None
    projects: List[str] = field(default_factory=list)
    people: List[str] = field(default_factory=list)
    rules: int = 0
    policies: int = 0
    # The other organizations on the cluster whose limits there are lifted.
    organizations_freed: List[str] = field(default_factory=list)


async def _purchase(db: AsyncSession, organization_id: int, cluster_id: str) -> tuple[PurchaseEnd, Set[int], Set[int]]:
    """The purchase as it stands, its rules on this cluster and the policies they leave empty."""
    from app.models.db_models import OrganizationMember, TenantAccessPolicy, TenantPolicyAssignment, TenantPolicyRule

    rules = (await db.execute(
        select(TenantPolicyRule.id, TenantPolicyRule.policy_id, TenantPolicyRule.project_name)
        .join(TenantAccessPolicy, TenantAccessPolicy.id == TenantPolicyRule.policy_id)
        .where(
            TenantAccessPolicy.organization_id == organization_id,
            TenantAccessPolicy.source == "orcahub",
            TenantPolicyRule.cluster_id == cluster_id,
        )
    )).all()
    policy_ids = {row.policy_id for row in rules}
    elsewhere = set((await db.execute(
        select(TenantPolicyRule.policy_id)
        .where(TenantPolicyRule.policy_id.in_(sorted(policy_ids)), TenantPolicyRule.cluster_id != cluster_id)
    )).scalars().all()) if policy_ids else set()
    people = set((await db.execute(
        select(func.lower(OrganizationMember.user_email))
        .join(TenantPolicyAssignment, TenantPolicyAssignment.org_member_id == OrganizationMember.id)
        .where(TenantPolicyAssignment.policy_id.in_(sorted(policy_ids)))
    )).scalars().all()) if policy_ids else set()
    pair = (organization_id, cluster_id)
    phase, access_ends_at = (await purchase_states(db, [pair]))[pair]
    purchase = PurchaseEnd(
        cluster_id=cluster_id,
        organization_id=organization_id,
        phase=phase,
        access_ends_at=access_ends_at,
        projects=sorted({row.project_name for row in rules}),
        people=sorted(people),
        rules=len(rules),
        policies=len(policy_ids - elsewhere),
    )
    return purchase, {row.id for row in rules}, policy_ids - elsewhere


async def _remove(db: AsyncSession, rule_ids: Set[int], policy_ids: Set[int]) -> None:
    from app.models.db_models import TenantAccessPolicy, TenantPolicyAssignment, TenantPolicyRule

    if policy_ids:
        await db.execute(delete(TenantPolicyAssignment).where(TenantPolicyAssignment.policy_id.in_(sorted(policy_ids))))
    if rule_ids:
        await db.execute(delete(TenantPolicyRule).where(TenantPolicyRule.id.in_(sorted(rule_ids))))
    if policy_ids:
        await db.execute(delete(TenantAccessPolicy).where(TenantAccessPolicy.id.in_(sorted(policy_ids))))


async def _run_by(db: AsyncSession, organization_ids: Set[int], emails: Set[str]) -> List[str]:
    """The names of these organizations that one of these accounts runs."""
    from app.models.db_models import Organization
    from app.services.cluster_parties import run_orgs

    if not emails or not organization_ids:
        return []
    run: Set[int] = set()
    for email in sorted(emails):
        run |= set(await run_orgs(db, email))
    return sorted((await db.execute(
        select(Organization.name).where(Organization.id.in_(sorted(organization_ids & run)))
    )).scalars().all())


async def preview_end(db: AsyncSession, organization_id: int, cluster_id: str) -> PurchaseEnd:
    """What End Purchase would do, read from the real party rules inside a savepoint that is rolled back."""
    purchase, rule_ids, policy_ids = await _purchase(db, organization_id, cluster_id)
    rows = await _holder_rows(db, cluster_id)
    others = {org_id for _id, org_id, _by in rows if org_id not in (None, organization_id)}
    runners = await _runners(db, others, {by for _id, org_id, by in rows if by and org_id != organization_id})
    whole_before = await _held_whole_by(db, runners, cluster_id)
    whole_after: Set[str] = set()
    try:
        async with db.begin_nested():
            await _remove(db, rule_ids, policy_ids)
            whole_after = await _held_whole_by(db, runners, cluster_id)
            raise _Rollback()
    except _Rollback:
        pass
    purchase.organizations_freed = await _run_by(db, others, whole_after - whole_before)
    return purchase


async def end_purchase(db: AsyncSession, organization_id: int, cluster_id: str) -> PurchaseEnd:
    """Remove the access the purchase gives on this cluster. Safe to repeat: then nothing is left to remove.

    important: one policy serves a project on every cluster, and a purchase on another cluster holds
    another lock. Its policies are held here before their rules are read, so a rule being added elsewhere
    is either seen, and the policy stays, or waits.
    """
    from app.models.db_models import TenantAccessPolicy

    await db.execute(
        select(TenantAccessPolicy.id)
        .where(TenantAccessPolicy.organization_id == organization_id, TenantAccessPolicy.source == "orcahub")
        .order_by(TenantAccessPolicy.id).with_for_update()
    )
    purchase, rule_ids, policy_ids = await _purchase(db, organization_id, cluster_id)
    await _remove(db, rule_ids, policy_ids)
    await db.commit()
    return purchase
