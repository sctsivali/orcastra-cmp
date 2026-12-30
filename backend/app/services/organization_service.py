"""CRUD for organizations, their members and cluster bindings.

Scoping: Admin sees all, Partner sees its own, Tenant sees assigned.
"""

import re
import logging
from itertools import count
from typing import Optional

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.sale_term import binding_kind
from app.models.cluster_access_models import ClusterAccessRequest
from app.models.db_models import Organization, OrganizationMember, OrganizationCluster
from app.services import ended_access, member_removals
from app.services.cluster_parties import RUNNING_ROLES
from app.services.shared_cluster_audit import (
    assert_cluster_safe_to_share,
    serialize_cluster_share,
)

logger = logging.getLogger(__name__)

CREATE_ATTEMPTS = 5
SLUG_NUMBER_ROOM = 7  # A dash and six digits.


def _slugify(name: str) -> str:
    """Generate URL-safe slug from organization name."""
    slug = name.lower().strip()
    slug = re.sub(r"[^\w\s-]", "", slug)
    slug = re.sub(r"[\s_]+", "-", slug)
    return re.sub(r"-+", "-", slug).strip("-")


class OrganizationService:
    """Service layer for organization management."""

    def __init__(self, db: AsyncSession):
        self.db = db

    # ------------------------------------------------------------------
    # Organization CRUD
    # ------------------------------------------------------------------

    async def list_organizations(
        self,
        user_email: Optional[str] = None,
        user_role: Optional[str] = None,
    ) -> list[Organization]:
        """Active organizations scoped by role.

        Admin (or no role, dev mode) sees all, Partner those it created or belongs to,
        Tenant those it belongs to.
        """
        query = select(Organization).where(Organization.is_active == True)

        if user_role == "admin" or user_role is None:
            # No role is dev mode.
            pass
        elif user_role == "partner":
            member_org_ids = (
                select(OrganizationMember.organization_id)
                .where(OrganizationMember.user_email == user_email)
            )
            query = query.where(
                (Organization.created_by == user_email) | (Organization.id.in_(member_org_ids))
            )
        else:
            member_org_ids = (
                select(OrganizationMember.organization_id)
                .where(OrganizationMember.user_email == user_email)
            )
            query = query.where(Organization.id.in_(member_org_ids))

        query = query.order_by(Organization.name)
        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def get_organization(self, org_id: int) -> Optional[Organization]:
        """Get a single organization by ID."""
        result = await self.db.execute(
            select(Organization)
            .where(Organization.id == org_id)
            .options(selectinload(Organization.members), selectinload(Organization.clusters))
        )
        return result.scalar_one_or_none()

    async def get_organization_by_slug(self, slug: str) -> Optional[Organization]:
        """Get a single organization by slug."""
        result = await self.db.execute(
            select(Organization).where(Organization.slug == slug)
        )
        return result.scalar_one_or_none()

    async def create_organization(
        self, name: str, description: Optional[str], created_by: str
    ) -> Organization:
        """Create an organization and add its creator with the legacy "member" role."""
        for attempts_left in reversed(range(CREATE_ATTEMPTS)):
            org = Organization(
                name=name,
                slug=await self._free_slug(name),
                description=description,
                created_by=created_by,
            )
            self.db.add(org)
            try:
                await self.db.flush()  # get org.id
                break
            except IntegrityError:
                # Another request took the slug after this one read it, for example a double click.
                await self.db.rollback()
                if not attempts_left:
                    raise

        # auto-add creator as member
        member = OrganizationMember(
            organization_id=org.id,
            user_email=created_by,
            role="member",
            invited_by=created_by,
        )
        self.db.add(member)
        await self.db.commit()
        await self.db.refresh(org)
        return org

    async def _free_slug(self, name: str) -> str:
        """The name's slug, or with the first number that is free."""
        slug = _slugify(name)
        stem = slug[:Organization.__table__.c.slug.type.length - SLUG_NUMBER_ROOM]
        taken = set((await self.db.execute(
            select(Organization.slug).where(or_(Organization.slug == slug, Organization.slug.like(f"{stem}-%")))
        )).scalars())
        if slug not in taken:
            return slug
        return next(numbered for n in count(2) if (numbered := f"{stem}-{n}") not in taken)

    async def update_organization(
        self, org_id: int, name: Optional[str] = None, description: Optional[str] = None
    ) -> Optional[Organization]:
        """Update organization details."""
        org = await self.get_organization(org_id)
        if not org:
            return None
        if name is not None:
            org.name = name
        if description is not None:
            org.description = description
        await self.db.commit()
        await self.db.refresh(org)
        return org

    async def migration_history(self, org_id: int) -> tuple[int, int]:
        """Migration jobs and plans that name this organization, as source or target.

        Their foreign keys are RESTRICT: a migration record is audit history and stays
        attached to the organization it ran for.
        """
        from app.models.migration_models import MigrationJob, MigrationPlan

        jobs = await self.db.scalar(
            select(func.count()).select_from(MigrationJob).where(
                or_(MigrationJob.source_organization_id == org_id, MigrationJob.target_organization_id == org_id)
            )
        )
        plans = await self.db.scalar(
            select(func.count()).select_from(MigrationPlan).where(
                or_(MigrationPlan.source_organization_id == org_id, MigrationPlan.target_organization_id == org_id)
            )
        )
        return int(jobs or 0), int(plans or 0)

    async def delete_organization(self, org_id: int, deleted_by: Optional[str] = None) -> bool:
        """Delete organization (cascades members + cluster bindings). The keys and certificates its people
        had only through it end soon after (services/ended_access.py)."""
        from app.services.key_party_bound import forget_cluster_bounds

        org = await self.get_organization(org_id)
        if not org:
            return False
        bound_clusters = sorted({binding.cluster_id for binding in org.clusters})
        # important: its access requests, then its own row, in the order an answer takes them
        # (cluster_access/requests.py). The cascade reaches requests and members before that row, and
        # somebody holding the one while waiting for the other would deadlock.
        await self.db.execute(
            select(ClusterAccessRequest.id).where(ClusterAccessRequest.organization_id == org_id)
            .order_by(ClusterAccessRequest.id).with_for_update()
        )
        await self.db.execute(select(Organization.id).where(Organization.id == org_id).with_for_update())
        await member_removals.hold_rosters(self.db, [org_id])
        await ended_access.record(self.db, await self._everybody_in(org), by=deleted_by)
        await self.db.delete(org)
        await self.db.commit()
        ended_access.kick()
        # Its bindings went with it, which moves who holds those clusters for every key's cached
        # bound (services/key_party_bound.py).
        for cluster_id in bound_clusters:
            forget_cluster_bounds(cluster_id)
        return True

    async def _everybody_in(self, org: Organization) -> list[ended_access.Left]:
        """Its members as they are now, whoever created it, who runs it without a member row, and whoever
        registered one of its clusters: that alone keeps a former member's key working on it."""
        people: list[ended_access.Left] = [
            (org.id, email, joined_at)
            for email, joined_at in (await self.db.execute(
                select(OrganizationMember.user_email, OrganizationMember.joined_at)
                .where(OrganizationMember.organization_id == org.id)
            )).tuples()
        ]
        # An organization OrcaHub manages was created by the sync, not by somebody who runs it.
        if org.source != "orcahub" and org.created_by:
            people.append((org.id, org.created_by, org.created_at))
        people += [
            (org.id, binding.registered_by, binding.registered_at)
            for binding in org.clusters if binding.registered_by
        ]
        return people

    # ------------------------------------------------------------------
    # Member management
    # ------------------------------------------------------------------

    async def list_members(self, org_id: int) -> list[OrganizationMember]:
        """List all members of an organization."""
        result = await self.db.execute(
            select(OrganizationMember)
            .where(OrganizationMember.organization_id == org_id)
            .order_by(OrganizationMember.role, OrganizationMember.user_email)
        )
        return list(result.scalars().all())

    async def add_member(
        self, org_id: int, user_email: str, role: str, invited_by: str
    ) -> OrganizationMember:
        """Add a member to an organization."""
        await member_removals.hold_rosters(self.db, [org_id])
        # check for existing membership
        existing = await self.db.execute(
            select(OrganizationMember)
            .where(
                OrganizationMember.organization_id == org_id,
                OrganizationMember.user_email == user_email,
            )
        )
        if existing.scalar_one_or_none():
            raise ValueError(f"User {user_email} is already a member of this organization")

        cancelled = await member_removals.cancel(self.db, org_id, user_email)
        member = OrganizationMember(
            organization_id=org_id,
            user_email=user_email,
            role=role,
            invited_by=invited_by,
        )
        self.db.add(member)
        await self.db.commit()
        await self.db.refresh(member)
        member_removals.log_let_in(user_email, org_id, role, removal_cancelled=cancelled)
        return member

    async def update_member_role(
        self, org_id: int, user_email: str, new_role: str, changed_by: str
    ) -> Optional[OrganizationMember]:
        """Update a member's role within an organization. A partner who becomes less loses the keys and
        certificates they made there."""
        await member_removals.hold_rosters(self.db, [org_id])
        result = await self.db.execute(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == org_id,
                OrganizationMember.user_email == user_email,
            )
        )
        member = result.scalar_one_or_none()
        if not member:
            return None
        previous_role, member.role = member.role, new_role
        if previous_role in RUNNING_ROLES and new_role not in RUNNING_ROLES:
            await ended_access.record(self.db, [(org_id, user_email, member.joined_at)], by=changed_by)
        await self.db.commit()
        ended_access.kick()
        await self.db.refresh(member)
        if previous_role != new_role:
            member_removals.log_let_in(user_email, org_id, new_role, was=previous_role)
        return member

    async def remove_member(self, org_id: int, user_email: str, removed_by: str) -> bool:
        """Remove a member from an organization, and from OrcaHub when it manages the organization."""
        await member_removals.hold_rosters(self.db, [org_id])
        result = await self.db.execute(
            delete(OrganizationMember).where(
                OrganizationMember.organization_id == org_id,
                func.lower(OrganizationMember.user_email) == user_email.strip().lower(),
            ).returning(OrganizationMember.organization_id, OrganizationMember.user_email, OrganizationMember.joined_at)
        )
        removed = result.tuples().all()
        await member_removals.record(self.db, removed, by=removed_by)
        await self.db.commit()
        ended_access.kick()
        if removed:
            member_removals.log_removed(user_email, [org_id])
        return bool(removed)

    # ------------------------------------------------------------------
    # Cluster binding
    # ------------------------------------------------------------------

    async def list_clusters(self, org_id: int) -> list[OrganizationCluster]:
        """List clusters bound to an organization."""
        result = await self.db.execute(
            select(OrganizationCluster)
            .where(OrganizationCluster.organization_id == org_id)
            .order_by(OrganizationCluster.registered_at)
        )
        return list(result.scalars().all())

    async def bind_cluster(
        self, org_id: int, cluster_id: str, registered_by: Optional[str], granted_by: Optional[str] = None,
    ) -> OrganizationCluster:
        """Bind a Vault cluster to an organization. `granted_by` names the administrator who bound a
        cluster it does not register, so the row never reads as a sale (core/sale_term.py)."""
        async with serialize_cluster_share(self.db, cluster_id):
            await assert_cluster_safe_to_share(
                self.db,
                cluster_id,
                prospective_organization_id=org_id,
                prospective_registered_by=registered_by,
            )
            existing = await self.db.execute(
                select(OrganizationCluster).where(
                    OrganizationCluster.organization_id == org_id,
                    OrganizationCluster.cluster_id == cluster_id,
                )
            )
            if existing.scalar_one_or_none():
                raise ValueError(f"Cluster {cluster_id} is already bound to this organization")

            binding = OrganizationCluster(
                organization_id=org_id,
                cluster_id=cluster_id,
                registered_by=registered_by,
                granted_by=None if registered_by else granted_by,
            )
            self.db.add(binding)
            await self.db.commit()
        await self.db.refresh(binding)
        return binding

    async def binding_kind(self, org_id: int, cluster_id: str) -> Optional[str]:
        """How the organization came to hold the cluster (core/sale_term.binding_kind), None when it does not."""
        row = (await self.db.execute(
            select(OrganizationCluster.registered_by, OrganizationCluster.granted_by, Organization.source)
            .join(Organization, Organization.id == OrganizationCluster.organization_id)
            .where(OrganizationCluster.organization_id == org_id, OrganizationCluster.cluster_id == cluster_id)
        )).first()
        return binding_kind(*row) if row is not None else None

    async def unbind_cluster(self, org_id: int, cluster_id: str) -> bool:
        """Remove cluster binding from an organization."""
        result = await self.db.execute(
            delete(OrganizationCluster).where(
                OrganizationCluster.organization_id == org_id,
                OrganizationCluster.cluster_id == cluster_id,
            )
        )
        await self.db.commit()
        return result.rowcount > 0

    # ------------------------------------------------------------------
    # Helpers for scoped access
    # ------------------------------------------------------------------

    async def user_has_access(self, org_id: int, user_email: str, user_role: str) -> bool:
        """Check if user has access to a given organization."""
        if user_role == "admin":
            return True

        org = await self.get_organization(org_id)
        if not org:
            return False

        if user_role == "partner" and org.created_by == user_email:
            return True

        result = await self.db.execute(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == org_id,
                OrganizationMember.user_email == user_email,
            )
        )
        return result.scalar_one_or_none() is not None

    async def get_user_cluster_ids(self, user_email: str, user_role: str) -> list[str]:
        """Cluster ids bound to the user's organizations; [] for admin means no filter.

        important: unused; never wire it into a live scope path. It scopes by membership and, for
        a partner, the organizations it created, and ignores OrganizationCluster.registered_by, so
        it misses a partner's own unbound clusters. Use app.core.org_scope.get_user_allowed_clusters
        instead.
        """
        if user_role == "admin":
            return []  # empty means no filter

        # Organizations the user created (partner) or belongs to.
        if user_role == "partner":
            org_ids_q = (
                select(Organization.id)
                .where(Organization.created_by == user_email)
            )
            member_org_ids_q = (
                select(OrganizationMember.organization_id)
                .where(OrganizationMember.user_email == user_email)
            )
            from sqlalchemy import union
            combined = union(org_ids_q, member_org_ids_q)
            result = await self.db.execute(combined)
            org_ids = [row[0] for row in result.fetchall()]
        else:
            result = await self.db.execute(
                select(OrganizationMember.organization_id)
                .where(OrganizationMember.user_email == user_email)
            )
            org_ids = [row[0] for row in result.fetchall()]

        if not org_ids:
            return ["__no_access__"]  # sentinel: no clusters accessible

        cluster_result = await self.db.execute(
            select(OrganizationCluster.cluster_id)
            .where(OrganizationCluster.organization_id.in_(org_ids))
        )
        cluster_ids = [row[0] for row in cluster_result.fetchall()]
        return cluster_ids if cluster_ids else ["__no_access__"]
