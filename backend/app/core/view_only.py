"""The clusters a Partner may look at because whoever runs them said so.

A grant (models/cluster_access_models.ClusterViewer) follows what it was given on: it counts only while
the cluster is still in the registration it was made for and the holder that gave it still holds the
cluster by a registered binding. Nothing has to be cleaned up for a grant to stop.

A viewer sees what the holder's side sees: every project where nobody else holds the cluster, and
otherwise `default`, the holder's projects and those of the customers it sold to there. Another party's
projects stay out.
"""

from __future__ import annotations

from typing import Collection, Dict, Optional, Set

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession


async def viewer_projects(
    db: AsyncSession, email: str, *, besides: Collection[str] = ()
) -> Dict[str, Optional[Set[str]]]:
    """Each cluster this address may view, and its projects there (None: all of them)."""
    from app.core.org_scope import _clusters_with_several_orgs, projects_named_for
    from app.models.cluster_access_models import ClusterViewer
    from app.models.cluster_registration_models import ClusterRegistration
    from app.models.db_models import Organization, OrganizationCluster

    address = (email or "").strip().lower()
    if not address:
        return {}
    rows = (await db.execute(
        select(ClusterViewer.cluster_id, ClusterViewer.organization_id, OrganizationCluster.registered_by)
        .join(ClusterRegistration, and_(
            ClusterRegistration.cluster_id == ClusterViewer.cluster_id,
            ClusterRegistration.registration_id == ClusterViewer.registration_id,
            ClusterRegistration.ended_at.is_(None),
        ))
        .join(OrganizationCluster, and_(
            OrganizationCluster.cluster_id == ClusterViewer.cluster_id,
            OrganizationCluster.registered_by.is_not(None),
            or_(
                OrganizationCluster.organization_id == ClusterViewer.organization_id,
                and_(
                    ClusterViewer.organization_id.is_(None),
                    OrganizationCluster.organization_id.is_(None),
                    OrganizationCluster.registered_by == ClusterViewer.registrant,
                ),
            ),
        ))
        .outerjoin(Organization, Organization.id == ClusterViewer.organization_id)
        .where(
            func.lower(ClusterViewer.user_email) == address,
            or_(ClusterViewer.organization_id.is_(None), Organization.is_active.is_(True)),
        )
    )).all()
    grants = {cluster: (org_id, registrant) for cluster, org_id, registrant in rows if cluster not in besides}
    if not grants:
        return {}
    shared = await _clusters_with_several_orgs(db)
    return {
        cluster: (
            await projects_named_for(db, cluster, await _side(db, cluster, org_id, registrant))
            if cluster in shared else None
        )
        for cluster, (org_id, registrant) in grants.items()
    }


async def _side(db: AsyncSession, cluster_id: str, organization_id: Optional[int], registrant: str) -> Set[int]:
    """The holder's organization and the customers it sold to on this cluster.

    A customer is an OrcaHub organization that provisioning bound to the cluster, on a key whose first
    organization is the holder or that the registrant minted (services/cluster_parties.side_keys).
    """
    from app.models.db_models import Organization, OrganizationOwnerKey
    from app.services.cluster_parties import key_sale_orgs
    from app.services.organization_owners import lends_party

    side = {organization_id} if organization_id is not None else set()
    keys = set()
    if organization_id is not None:
        first = (
            select(OrganizationOwnerKey.api_key_id, func.min(Organization.id).label("home"))
            .join(Organization, Organization.id == OrganizationOwnerKey.organization_id)
            .where(Organization.is_active.is_(True), Organization.created_by == "system", lends_party())
            .group_by(OrganizationOwnerKey.api_key_id)
            .subquery()
        )
        keys |= set((await db.execute(
            select(first.c.api_key_id).where(first.c.home == organization_id)
        )).scalars().all())
    keys |= set((await db.execute(
        select(OrganizationOwnerKey.api_key_id)
        .join(Organization, Organization.id == OrganizationOwnerKey.organization_id)
        .where(Organization.is_active.is_(True), Organization.created_by == registrant, lends_party())
    )).scalars().all())
    for key in sorted(keys):
        side |= await key_sale_orgs(db, key, {cluster_id})
    return side
