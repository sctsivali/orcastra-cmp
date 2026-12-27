"""Whether somebody could still make an API key or a certificate for a cluster today.

A key and a certificate stay for as long as their maker could make them again. It is asked after a
removal (services/ended_access.py), without a request of that person, so the role comes from the
identity provider and the reach from the database.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from sqlalchemy import and_, func, or_, select

from app.core.rbac import Role, get_highest_role
from app.models.db_models import Organization, OrganizationCluster, OrganizationMember
from app.services.authentik_role_reading import ENDED_REASONS
from app.services.cluster_parties import RUNNING_ROLES


async def role_now(email: str) -> Optional[Role]:
    """The role this account has now, or None when the identity provider did not answer.

    An account that is gone, disabled or not one person is a Tenant: it can make nothing. Where roles
    cannot be read at all (no Authentik API token), everybody counts as a Partner and their
    organizations decide alone. An Administrator there can lose a key by leaving an organization, which
    is the smaller harm: waiting for an answer that never comes would leave every key alive.
    """
    from app.services.authentik_sync import get_authentik_sync

    reading = await get_authentik_sync().read_current_roles(email)
    if reading.roles is not None:
        return get_highest_role(sorted(reading.roles))
    if reading.reason in ENDED_REASONS:
        return Role.TENANT
    return Role.PARTNER if reading.reason == "authentik_not_configured" else None


async def reaches_as_a_partner(db: Any, email: str, cluster_id: str, *, running: bool = False) -> bool:
    """Whether a Partner with this address, in any letter case, may put this cluster in a new API key.

    A row of any role in an organization that holds the cluster counts, as it does for the dashboard:
    a key of somebody who does not run that organization is narrowed when it is used
    (services/key_party_bound.py).

    important: a cluster that was only sold to the organization does not count, for a buyer nor for the
    seller that provisioning recorded as the buyer's creator. A key outlives what was paid for, and
    everybody who ever connected OrcaHub would keep the cluster through its buyers.

    `running`: only where they decide about the cluster themselves, as a partner or the creator of an
    organization that holds it, or as the registrant of one that no organization holds.
    """
    registered = func.lower(OrganizationCluster.registered_by) == email
    member = func.lower(OrganizationMember.user_email) == email
    if running:
        registered = and_(registered, OrganizationCluster.organization_id.is_(None))
        member = and_(member, OrganizationMember.role.in_(RUNNING_ROLES))
    held = or_(
        OrganizationCluster.registered_by.is_not(None),
        OrganizationCluster.granted_by.is_not(None),
        Organization.source != "orcahub",
    )
    return (await db.execute(
        select(OrganizationCluster.id)
        .outerjoin(Organization, Organization.id == OrganizationCluster.organization_id)
        .outerjoin(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .where(
            OrganizationCluster.cluster_id == cluster_id,
            or_(
                registered,
                and_(
                    Organization.is_active == True,  # noqa: E712 - SQLAlchemy column comparison
                    or_(
                        and_(member, held),
                        and_(func.lower(Organization.created_by) == email, Organization.source != "orcahub"),
                    ),
                ),
            ),
        )
        .limit(1)
    )).first() is not None


async def may_hold_certificate(db: Any, metadata: Mapping[str, Any]) -> bool:
    """Whether its owner, a Partner who reaches the cluster, could be given this certificate again.

    important: LXD answers a certificate without the dashboard, so nothing narrows it when it is used.
    It needs what lxd_key_bounds.authorize_new_key asks: the cluster whole, or for one project a
    project their own organization names.
    """
    from app.services.cluster_parties import clusters_held_by_another_party
    from app.services.lxd_key_bounds import projects_own_policies_name

    # As they signed in when they made it, which is how the rules for a new key compare addresses.
    email, cluster_id = str(metadata.get("owner_email") or ""), str(metadata.get("node") or "")
    if cluster_id not in await clusters_held_by_another_party(db, email, {cluster_id}):
        return True
    project = metadata.get("project")
    return metadata.get("auth_level") == "standard" and project != "default" and (
        project in await projects_own_policies_name(db, email, cluster_id)
    )
