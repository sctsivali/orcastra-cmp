"""Give every purchase binding of a fixture a purchase that still runs.

A purchase counts as a holder only while something bought gives access on the cluster
(core/sale_term.ended_purchases), so a fixture that means "a buyer holds it too" needs its rule.
"""

from typing import Any, List, Type

from sqlalchemy import select

from app.models.db_models import (
    Organization,
    OrganizationCluster,
    OrganizationMember,
    OrganizationOwnerKey,
    TenantAccessPolicy,
    TenantPolicyAssignment,
    TenantPolicyRule,
)
from tests._sqlite_session import sqlite_session, with_json_tables


def party_session(*more_json: Type[Any]) -> Any:
    """The tables the party rules read."""
    wanted = dict.fromkeys((TenantAccessPolicy, TenantPolicyRule, TenantPolicyAssignment, *more_json))
    return with_json_tables(
        sqlite_session(Organization, OrganizationMember, OrganizationCluster, OrganizationOwnerKey), *wanted
    )


async def keep_purchases_running(db: Any) -> None:
    have = set((await db.execute(
        select(TenantAccessPolicy.organization_id, TenantPolicyRule.cluster_id)
        .join(TenantPolicyRule, TenantPolicyRule.policy_id == TenantAccessPolicy.id)
    )).all())
    bought: List[Any] = (await db.execute(
        select(OrganizationCluster.organization_id, OrganizationCluster.cluster_id)
        .join(Organization, Organization.id == OrganizationCluster.organization_id)
        .where(OrganizationCluster.registered_by.is_(None), OrganizationCluster.granted_by.is_(None),
               Organization.source == "orcahub")
    )).all()
    for org_id, cluster_id in bought:
        if (org_id, cluster_id) in have:
            continue
        policy = TenantAccessPolicy(organization_id=org_id, name=f"auto:{cluster_id}-{org_id}", source="orcahub",
                                    created_by="orcahub-provisioning")
        db.add(policy)
        await db.commit()
        db.add(TenantPolicyRule(policy_id=policy.id, cluster_id=cluster_id, project_name=f"bought-{org_id}",
                                permissions=["view", "operate"]))
        await db.commit()
    db.statements.clear()  # a test that counts statements counts the caller's, not the fixture's
