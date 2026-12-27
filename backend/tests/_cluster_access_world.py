"""One cluster two people care about, for the access request tests.

`lab` is registered by a local organization, `synced` by one whose roster OrcaHub owns, `alone` by a
person without an organization, and `shared` by two organizations.
"""

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Optional

from app.core.auth import AuthenticatedUser
from app.models.cluster_access_models import ClusterAccessRequest, ClusterViewer
from app.models.cluster_registration_models import ClusterRegistration, ClusterRegistrationAdoption
from app.models.db_models import (
    IdentityBinding,
    Organization,
    OrganizationCluster,
    OrganizationMember,
    OrganizationOwnerKey,
    TenantAccessPolicy,
    TenantPolicyRule,
)
from tests._sqlite_session import org_tables, sqlite_session, with_json_tables

ISSUER = "https://idp.example.test/"
RUNNER, OTHER_RUNNER = "runner@example.test", "other-runner@example.test"
SYNCED_RUNNER = "synced-runner@example.test"
LONER = "loner@example.test"
MEMBER, TENANT = "member@example.test", "tenant@example.test"
ASKER, STRANGER, ADMIN = "Asker@Example.test", "stranger@example.test", "ops@example.test"
LOCAL, SYNCED, SECOND = 1, 2, 3


def user(email: str, group: str = "role_partner", *, subject: Optional[str] = None) -> AuthenticatedUser:
    sub = subject or f"sub-{email.lower()}"
    return AuthenticatedUser(
        user_id=sub, email=email, groups=[group], raw_claims={"iss": ISSUER, "sub": sub, "email": email}
    )


def admin() -> AuthenticatedUser:
    return user(ADMIN, "role_admin")


async def world() -> Any:
    db = with_json_tables(
        sqlite_session(
            *org_tables(), ClusterRegistration, ClusterRegistrationAdoption, IdentityBinding,
        ),
        TenantAccessPolicy, TenantPolicyRule,
    )
    db.add_all([
        Organization(id=LOCAL, name="Lab Team", slug="lab-team", source="local", created_by="x@example.test"),
        Organization(id=SYNCED, name="Synced Team", slug="synced-team", source="orcahub", external_id="ext-2",
                     api_key_id="oak_one", created_by="system"),
        Organization(id=SECOND, name="Second Team", slug="second-team", source="local", created_by="y@example.test"),
    ])
    await db.commit()
    db.add_all([
        OrganizationOwnerKey(organization_id=SYNCED, api_key_id="oak_two", added_via="enroll"),
        OrganizationMember(organization_id=LOCAL, user_email=RUNNER, role="partner"),
        OrganizationMember(organization_id=LOCAL, user_email=MEMBER, role="member"),
        OrganizationMember(organization_id=LOCAL, user_email=TENANT, role="tenant"),
        OrganizationMember(organization_id=SYNCED, user_email=SYNCED_RUNNER, role="partner"),
        OrganizationMember(organization_id=SECOND, user_email=OTHER_RUNNER, role="partner"),
        OrganizationCluster(organization_id=LOCAL, cluster_id="lab", registered_by=RUNNER),
        OrganizationCluster(organization_id=SYNCED, cluster_id="synced", registered_by=SYNCED_RUNNER),
        OrganizationCluster(organization_id=None, cluster_id="alone", registered_by=LONER),
        OrganizationCluster(organization_id=LOCAL, cluster_id="shared", registered_by=RUNNER),
        OrganizationCluster(organization_id=SECOND, cluster_id="shared", registered_by=OTHER_RUNNER),
        # A sale: provisioning bound the buyer, nobody registered it.
        OrganizationCluster(organization_id=SECOND, cluster_id="sold", registered_by=None),
    ])
    # The first request a token makes binds its address to its account (services/identity_binding.py).
    db.add(IdentityBinding(issuer=ISSUER, email=ASKER.lower(), subject=f"sub-{ASKER.lower()}"))
    db.add(ClusterRegistrationAdoption(id=1, adopted=0))
    for cluster in ("lab", "synced", "alone", "shared", "sold"):
        db.add(ClusterRegistration(cluster_id=cluster, registration_id=f"reg-{cluster}"))
    await db.commit()
    return db


def maker(db: Any):
    """The same session for code that opens its own."""
    @asynccontextmanager
    async def _session() -> AsyncIterator[Any]:
        yield db

    return _session
