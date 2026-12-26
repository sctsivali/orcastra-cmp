"""Who runs a registered cluster, and so may let someone else in.

A holder is an active organization that registered the cluster, or the registrant when the cluster has
no organization. important: a binding provisioning wrote for a sale names no registrant and is not a
holder; counting it would let a buyer hand out the seller's cluster.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Set

from sqlalchemy import or_, select

from app.core.auth import AuthenticatedUser
from app.core.rbac import Role, get_highest_role, resolve_roles
from app.models.db_models import Organization, OrganizationCluster
from app.services.cluster_parties import buyers_own_clusters, run_orgs, run_rosters


@dataclass(frozen=True)
class Holder:
    cluster_id: str
    organization_id: Optional[int] = None
    organization_name: Optional[str] = None
    synced: bool = False
    registrant: Optional[str] = None


def is_admin(user: AuthenticatedUser) -> bool:
    return get_highest_role(resolve_roles(user)) == Role.ADMIN


async def holders_of(db: Any, cluster_ids: Optional[Iterable[str]] = None) -> Dict[str, List[Holder]]:
    """Every holder per cluster, oldest binding first. None reads every cluster."""
    statement = (
        select(
            OrganizationCluster.cluster_id,
            OrganizationCluster.organization_id,
            OrganizationCluster.registered_by,
            Organization.name,
            Organization.source,
        )
        .outerjoin(Organization, Organization.id == OrganizationCluster.organization_id)
        .where(
            OrganizationCluster.registered_by.is_not(None),
            or_(OrganizationCluster.organization_id.is_(None), Organization.is_active.is_(True)),
        )
        .order_by(OrganizationCluster.id)
    )
    if cluster_ids is not None:
        statement = statement.where(OrganizationCluster.cluster_id.in_(sorted(set(cluster_ids))))
    found: Dict[str, List[Holder]] = defaultdict(list)
    for cluster_id, org_id, registrant, name, source in (await db.execute(statement)).all():
        found[cluster_id].append(
            Holder(cluster_id, org_id, name, source == "orcahub", registrant)
        )
    return dict(found)


async def answerable(
    db: Any, user: AuthenticatedUser, cluster_ids: Optional[Iterable[str]] = None
) -> Dict[str, List[Holder]]:
    """The holders this user speaks for, per cluster. An Administrator speaks for every one."""
    found = await holders_of(db, cluster_ids)
    if is_admin(user):
        return found
    own = set(await run_orgs(db, user.email or ""))
    buyers_own = await buyers_own_clusters(db, user.email or "")
    mine = {
        cluster: [
            h for h in rows
            if (
                h.organization_id in own and cluster not in buyers_own.get(h.organization_id, ())
                if h.organization_id is not None else h.registrant == user.email
            )
        ]
        for cluster, rows in found.items()
    }
    return {cluster: rows for cluster, rows in mine.items() if rows}


async def runs(db: Any, user: AuthenticatedUser) -> Set[int]:
    """The organizations this user may let people into, an Administrator's role left out."""
    return await run_rosters(db, user.email or "")


def full_access_blocked(holder: Holder, runs_orgs: Set[int]) -> Optional[str]:
    """Why someone who runs `runs_orgs` cannot make a partner of this holder, as a code, or None."""
    if holder.organization_id is None:
        return "no_organization"
    # OrcaHub adds a member only on the word of a partner of that organization, whatever the approver
    # is here.
    if holder.synced and holder.organization_id not in runs_orgs:
        return "needs_partner"
    return None
