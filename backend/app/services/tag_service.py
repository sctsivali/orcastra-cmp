"""
Tags, categories, assignments and per-user tag visibility.

PostgreSQL is the source of truth and Redis caches reads. Assignments are mirrored to the
resource's LXD `user.tags` config, where LXD itself keeps tags.
"""

import logging
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from datetime import datetime, timezone
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete, func, and_, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.models.db_models import Tag, TagCategory, TagAssignment, UserTagVisibility
from app.models.schemas import (
    TagCreate, TagUpdate, TagResponse,
    TagCategoryCreate, TagCategoryUpdate, TagCategoryResponse,
    TagGrouped, ResourceTagsResponse, TagStatistics,
    TagListResponse, TagStatsResponse,
    BulkTagAssignRequest, BulkTagAssignResponse,
    UserTagVisibilitySettings, UserTagVisibilityResponse,
)
from app.core.cache import get_cache_manager, get_resource_list_generation
from app.services.lxd.utils import wait_for_lxd_operation
from app.core.blocking import run_peer_read, run_peer_write
from app.core.lxd_errors import cluster_call_error
from app.core.lxd_path import safe_segment
from app.core.org_scope import can_view_instance
from app.services.lxd.lazy_client import connect_or_get_client

logger = logging.getLogger(__name__)

TAG_OPERATION_WAIT_SECONDS = 30
# A connect, a read, a write and the wait for its operation.
TAG_WRITE_WALL_SECONDS = 60.0

# ============================================
# Default Tag Categories (System Tags)
# ============================================

DEFAULT_CATEGORIES = [
    {
        "prefix": "loc_",
        "name": "Location",
        "description": "Physical location or data center",
        "color": "#3b82f6",  # Blue
        "icon": "map-pin",
        "sort_order": 1,
        "is_system": True,
    },
    {
        "prefix": "reg_",
        "name": "Region",
        "description": "Geographic region or zone",
        "color": "#06b6d4",  # Cyan
        "icon": "globe",
        "sort_order": 2,
        "is_system": True,
    },
    {
        "prefix": "vend_",
        "name": "Vendor",
        "description": "Vendor or provider",
        "color": "#8b5cf6",  # Violet
        "icon": "building",
        "sort_order": 3,
        "is_system": True,
    },
    {
        "prefix": "own_",
        "name": "Ownership",
        "description": "Asset ownership or responsibility",
        "color": "#f59e0b",  # Amber
        "icon": "user-check",
        "sort_order": 4,
        "is_system": True,
    },
    {
        "prefix": "env_",
        "name": "Environment",
        "description": "Deployment environment (production, staging, dev)",
        "color": "#10b981",  # Emerald
        "icon": "layers",
        "sort_order": 5,
        "is_system": True,
    },
    {
        "prefix": "app_",
        "name": "Application",
        "description": "Application type or workload",
        "color": "#ec4899",  # Pink
        "icon": "package",
        "sort_order": 6,
        "is_system": True,
    },
    {
        "prefix": "sla_",
        "name": "SLA Level",
        "description": "Service level agreement tier",
        "color": "#ef4444",  # Red
        "icon": "shield-check",
        "sort_order": 7,
        "is_system": True,
    },
    {
        "prefix": "cost_",
        "name": "Cost Center",
        "description": "Cost center or billing code",
        "color": "#84cc16",  # Lime
        "icon": "wallet",
        "sort_order": 8,
        "is_system": True,
    },
]

# Cache TTLs, in seconds.
CACHE_TTL_TAGS = 300
CACHE_TTL_CATEGORIES = 600
CACHE_TTL_STATS = 120


class TagService:
    """Tag and category operations on one database session, with LXD sync and Redis caching."""
    
    def __init__(self, db: AsyncSession, lxd_service=None):
        self.db = db
        self.lxd_service = lxd_service
        self.cache = get_cache_manager()
    
    # ============================================
    # Tag Classification Utilities
    # ============================================
    
    @staticmethod
    def classify_tag(tag: str) -> Tuple[str, str]:
        """Split a tag into (known prefix, value), or ("other", tag)."""
        known_prefixes = ["loc_", "reg_", "vend_", "own_", "env_", "app_", "sla_", "cost_"]
        
        for prefix in known_prefixes:
            if tag.startswith(prefix):
                return (prefix, tag[len(prefix):])
        
        return ("other", tag)
    
    @staticmethod
    def get_display_name(tag: str) -> str:
        """Human-readable name for a tag, ex; "loc_jakarta" -> "Jakarta"."""
        _, value = TagService.classify_tag(tag)
        return value.replace("-", " ").replace("_", " ").title()
    
    @staticmethod
    def group_tags(tags: List[str]) -> TagGrouped:
        """Group tags by their category prefix."""
        grouped = TagGrouped()
        
        prefix_map = {
            "loc_": "location",
            "reg_": "region",
            "vend_": "vendor",
            "own_": "ownership",
            "env_": "environment",
            "app_": "application",
            "sla_": "sla",
            "cost_": "cost_center",
        }
        
        for tag in tags:
            prefix, value = TagService.classify_tag(tag)
            
            if prefix in prefix_map:
                category_name = prefix_map[prefix]
                getattr(grouped, category_name).append(value)
            else:
                grouped.other.append(tag)
        
        return grouped
    
    @staticmethod
    def validate_tag_name(tag: str) -> Tuple[bool, str]:
        """Check a tag name: at most 100 of `[a-z0-9_-]`, starting with a letter."""
        if not tag:
            return False, "Tag name cannot be empty"
        
        if len(tag) > 100:
            return False, "Tag name cannot exceed 100 characters"
        
        # Allow format: prefix_value or simple value
        pattern = r'^[a-z][a-z0-9_-]*$'
        if not re.match(pattern, tag):
            return False, "Tag must be lowercase, start with a letter, and contain only letters, numbers, dashes, and underscores"
        
        return True, ""
    
    # ============================================
    # Category Operations
    # ============================================
    
    async def initialize_default_categories(self) -> int:
        """Create the default categories that do not exist yet. Called at application startup."""
        created_count = 0

        for cat_data in DEFAULT_CATEGORIES:
            result = await self.db.execute(
                select(TagCategory).where(TagCategory.prefix == cat_data["prefix"])
            )
            existing = result.scalar_one_or_none()
            
            if not existing:
                category = TagCategory(**cat_data)
                self.db.add(category)
                created_count += 1
                logger.info(f"Created default category: {cat_data['prefix']}")
        
        if created_count > 0:
            await self.db.commit()
            self._invalidate_tag_cache()
        
        return created_count
    
    async def list_categories(self, include_inactive: bool = False) -> List[TagCategoryResponse]:
        """Tag categories with their tag counts, cached."""
        cache_key = f"categories:all:{include_inactive}"
        cached = self.cache.get("tags", cache_key)
        if cached:
            return [TagCategoryResponse(**c) for c in cached]
        tag_generation = get_resource_list_generation(self.cache, "tags")
        
        query = select(TagCategory).order_by(TagCategory.sort_order)
        if not include_inactive:
            query = query.where(TagCategory.is_active == True)
        
        result = await self.db.execute(query)
        categories = result.scalars().all()
        
        count_query = select(
            Tag.category_id,
            func.count(Tag.id).label("count")
        ).group_by(Tag.category_id)
        count_result = await self.db.execute(count_query)
        counts = {row.category_id: row.count for row in count_result}
        
        response = []
        for cat in categories:
            cat_dict = {
                "id": cat.id,
                "prefix": cat.prefix,
                "name": cat.name,
                "description": cat.description,
                "color": cat.color,
                "icon": cat.icon,
                "sort_order": cat.sort_order,
                "is_active": cat.is_active,
                "is_system": cat.is_system,
                "created_at": cat.created_at,
                "updated_at": cat.updated_at,
                "tag_count": counts.get(cat.id, 0),
            }
            response.append(TagCategoryResponse(**cat_dict))
        
        # Cache only if no tag or category mutation completed during the reads.
        if get_resource_list_generation(self.cache, "tags") == tag_generation:
            self.cache.set(
                "tags",
                cache_key,
                [r.model_dump() for r in response],
                ttl=CACHE_TTL_CATEGORIES,
            )
        else:
            logger.info("Not caching tag categories: tag data changed during the read")
        
        return response
    
    async def get_category_by_prefix(self, prefix: str) -> Optional[TagCategory]:
        result = await self.db.execute(
            select(TagCategory).where(TagCategory.prefix == prefix)
        )
        return result.scalar_one_or_none()
    
    async def create_category(self, data: TagCategoryCreate) -> TagCategoryResponse:
        prefix = data.prefix if data.prefix.endswith("_") else f"{data.prefix}_"

        existing = await self.get_category_by_prefix(prefix)
        if existing:
            raise ValueError(f"Category with prefix '{prefix}' already exists")
        
        category = TagCategory(
            prefix=prefix,
            name=data.name,
            description=data.description,
            color=data.color,
            icon=data.icon,
            sort_order=data.sort_order,
            is_active=data.is_active,
            is_system=False,
        )
        
        self.db.add(category)
        await self.db.commit()
        await self.db.refresh(category)
        
        self._invalidate_tag_cache()
        
        return TagCategoryResponse(
            id=category.id,
            prefix=category.prefix,
            name=category.name,
            description=category.description,
            color=category.color,
            icon=category.icon,
            sort_order=category.sort_order,
            is_active=category.is_active,
            is_system=category.is_system,
            created_at=category.created_at,
            updated_at=category.updated_at,
            tag_count=0,
        )
    
    async def update_category(self, category_id: int, data: TagCategoryUpdate) -> TagCategoryResponse:
        result = await self.db.execute(
            select(TagCategory).where(TagCategory.id == category_id)
        )
        category = result.scalar_one_or_none()
        
        if not category:
            raise ValueError(f"Category with ID {category_id} not found")
        
        update_data = data.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            if hasattr(category, field):
                setattr(category, field, value)
        
        await self.db.commit()
        await self.db.refresh(category)
        
        self._invalidate_tag_cache()
        
        count_result = await self.db.execute(
            select(func.count(Tag.id)).where(Tag.category_id == category_id)
        )
        tag_count = count_result.scalar() or 0
        
        return TagCategoryResponse(
            id=category.id,
            prefix=category.prefix,
            name=category.name,
            description=category.description,
            color=category.color,
            icon=category.icon,
            sort_order=category.sort_order,
            is_active=category.is_active,
            is_system=category.is_system,
            created_at=category.created_at,
            updated_at=category.updated_at,
            tag_count=tag_count,
        )
    
    # ============================================
    # Tag Operations
    # ============================================
    
    async def list_tags(
        self,
        category_id: Optional[int] = None,
        search: Optional[str] = None,
        user_id: Optional[str] = None,
        include_usage: bool = True,
    ) -> TagListResponse:
        """Tags filtered by category, search text and the user's visibility settings."""
        cache_key = f"tags:list:{category_id}:{search}:{user_id}"
        cached = self.cache.get("tags", cache_key)
        if cached and not include_usage:  # Only the list without usage counts is cached.
            return TagListResponse(**cached)
        tag_generation = get_resource_list_generation(self.cache, "tags")
        
        query = select(Tag).options(selectinload(Tag.category))
        
        if category_id:
            query = query.where(Tag.category_id == category_id)
        
        if search:
            search_pattern = f"%{search.lower()}%"
            query = query.where(
                or_(
                    Tag.name.ilike(search_pattern),
                    Tag.display_name.ilike(search_pattern),
                )
            )
        
        if user_id:
            visibility = await self.get_user_visibility(user_id)
            if visibility and visibility.visibility_mode != "all":
                if visibility.visibility_mode == "whitelist":
                    if visibility.visible_tags:
                        query = query.where(Tag.name.in_(visibility.visible_tags))
                elif visibility.visibility_mode == "blacklist":
                    if visibility.hidden_tags:
                        query = query.where(~Tag.name.in_(visibility.hidden_tags))
        
        query = query.order_by(Tag.name)
        
        result = await self.db.execute(query)
        tags = result.scalars().all()
        
        categories = await self.list_categories()

        tag_responses = []
        for tag in tags:
            cat_response = None
            if tag.category:
                cat_response = TagCategoryResponse(
                    id=tag.category.id,
                    prefix=tag.category.prefix,
                    name=tag.category.name,
                    description=tag.category.description,
                    color=tag.category.color,
                    icon=tag.category.icon,
                    sort_order=tag.category.sort_order,
                    is_active=tag.category.is_active,
                    is_system=tag.category.is_system,
                    created_at=tag.category.created_at,
                    updated_at=tag.category.updated_at,
                    tag_count=0,
                )
            
            tag_responses.append(TagResponse(
                id=tag.id,
                name=tag.name,
                display_name=tag.display_name,
                description=tag.description,
                color=tag.color or (tag.category.color if tag.category else "#6b7280"),
                category_id=tag.category_id,
                category=cat_response,
                is_system=tag.is_system,
                usage_count=tag.usage_count,
                created_by=tag.created_by,
                created_at=tag.created_at,
                updated_at=tag.updated_at,
            ))
        
        response = TagListResponse(
            tags=tag_responses,
            total=len(tag_responses),
            categories=categories,
        )
        
        if (
            not include_usage
            and get_resource_list_generation(self.cache, "tags") == tag_generation
        ):
            self.cache.set("tags", cache_key, response.model_dump(), ttl=CACHE_TTL_TAGS)
        elif not include_usage:
            logger.info("Not caching tag list: tag data changed during the read")
        
        return response
    
    async def tenant_tag_list(self, response: TagListResponse) -> TagListResponse:
        """The tag list for a Tenant: system tags and the tags on instances it may view.

        The catalogue is shared by every organization, so its names, authors and counts describe
        other customers. Each count is over the caller's own instances.
        """
        rows = await self.db.execute(
            select(
                Tag.name, TagAssignment.resource_host, TagAssignment.resource_project, TagAssignment.resource_id
            )
            .join(Tag, Tag.id == TagAssignment.tag_id)
            .where(TagAssignment.resource_type == "instance")
        )
        counts: Dict[str, int] = {}
        for name, host, project, instance in rows.all():
            if host and can_view_instance(host, project or "default", instance):
                counts[name] = counts.get(name, 0) + 1

        kept = [tag for tag in response.tags if tag.is_system or tag.name in counts]
        per_category: Dict[Optional[int], int] = {}
        for tag in kept:
            per_category[tag.category_id] = per_category.get(tag.category_id, 0) + 1
        return TagListResponse(
            tags=[
                tag.model_copy(update={"usage_count": counts.get(tag.name, 0), "created_by": None}) for tag in kept
            ],
            total=len(kept),
            categories=[
                category.model_copy(update={"tag_count": per_category.get(category.id, 0)})
                for category in response.categories
                if category.is_system or category.id in per_category
            ],
        )

    async def get_or_create_tag(
        self,
        tag_name: str,
        user_id: Optional[str] = None,
        auto_categorize: bool = True,
    ) -> Tag:
        """The tag with this name, created and categorized by its prefix when it does not exist."""
        tag_name = tag_name.lower().strip()

        is_valid, error = self.validate_tag_name(tag_name)
        if not is_valid:
            raise ValueError(error)

        result = await self.db.execute(
            select(Tag).where(Tag.name == tag_name)
        )
        existing = result.scalar_one_or_none()

        if existing:
            return existing

        category_id = None
        display_name = self.get_display_name(tag_name)
        
        if auto_categorize:
            prefix, _ = self.classify_tag(tag_name)
            if prefix != "other":
                category = await self.get_category_by_prefix(prefix)
                if category:
                    category_id = category.id
        
        tag = Tag(
            name=tag_name,
            display_name=display_name,
            category_id=category_id,
            created_by=user_id,
        )
        
        self.db.add(tag)
        try:
            await self.db.commit()
        except IntegrityError:
            # Somebody else made it between the read and this write.
            await self.db.rollback()
            made = (await self.db.execute(select(Tag).where(Tag.name == tag_name))).scalar_one_or_none()
            if made is None:
                raise
            return made
        await self.db.refresh(tag)
        
        logger.info(f"Created new tag: {tag_name} (category_id={category_id})")

        self._invalidate_tag_cache()
        
        return tag
    
    async def create_tag(self, data: TagCreate, user_id: Optional[str] = None) -> TagResponse:
        """Create a tag; without an explicit category it takes the one its prefix names."""
        tag_name = data.name.lower().strip()

        is_valid, error = self.validate_tag_name(tag_name)
        if not is_valid:
            raise ValueError(error)

        result = await self.db.execute(
            select(Tag).where(Tag.name == tag_name)
        )
        if result.scalar_one_or_none():
            raise ValueError(f"Tag '{tag_name}' already exists")

        category_id = data.category_id
        if not category_id:
            prefix, _ = self.classify_tag(tag_name)
            if prefix != "other":
                category = await self.get_category_by_prefix(prefix)
                if category:
                    category_id = category.id
        
        tag = Tag(
            name=tag_name,
            display_name=data.display_name or self.get_display_name(tag_name),
            description=data.description,
            color=data.color,
            category_id=category_id,
            created_by=user_id,
        )
        
        self.db.add(tag)
        await self.db.commit()
        await self.db.refresh(tag)
        
        if tag.category_id:
            await self.db.refresh(tag, ["category"])
        
        self._invalidate_tag_cache()
        
        return self._tag_to_response(tag)
    
    async def update_tag(self, tag_id: int, data: TagUpdate) -> TagResponse:
        result = await self.db.execute(
            select(Tag).options(selectinload(Tag.category)).where(Tag.id == tag_id)
        )
        tag = result.scalar_one_or_none()
        
        if not tag:
            raise ValueError(f"Tag with ID {tag_id} not found")
        
        update_data = data.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            if hasattr(tag, field):
                setattr(tag, field, value)
        
        await self.db.commit()
        await self.db.refresh(tag)
        
        self._invalidate_tag_cache()
        
        return self._tag_to_response(tag)
    
    async def delete_tag(self, tag_id: int) -> bool:
        """Delete a tag and all its assignments."""
        result = await self.db.execute(
            select(Tag).where(Tag.id == tag_id)
        )
        tag = result.scalar_one_or_none()
        
        if not tag:
            raise ValueError(f"Tag with ID {tag_id} not found")
        
        if tag.is_system:
            raise ValueError("Cannot delete system tags")
        
        await self.db.delete(tag)
        await self.db.commit()
        
        self._invalidate_tag_cache()
        
        logger.info(f"Deleted tag: {tag.name}")
        return True
    
    # ============================================
    # Tag Assignment Operations
    # ============================================
    
    async def assign_tags_to_resource(
        self,
        request: BulkTagAssignRequest,
        user_id: Optional[str] = None,
        sync_to_lxd: bool = True,
    ) -> BulkTagAssignResponse:
        """Assign tags to a resource, creating missing tags, then mirror them to LXD `user.tags`."""
        return await self._write_tags(request, user_id, sync_to_lxd, replace=False)

    async def _write_tags(
        self, request: BulkTagAssignRequest, user_id: Optional[str], sync_to_lxd: bool, *, replace: bool,
    ) -> BulkTagAssignResponse:
        """Add the named tags; with `replace`, also drop the ones not named.

        important: the drop and the additions are one transaction, so a write that fails leaves the
        tags there were. A missing tag is created first, in a transaction of its own.
        """
        assigned_tags: List[str] = []
        failed_tags: List[str] = []
        unread = False
        wanted: Dict[str, int] = {}
        for tag_name in dict.fromkeys(name for name in (raw.lower().strip() for raw in request.tags) if name):
            try:
                wanted[tag_name] = (await self.get_or_create_tag(tag_name, user_id)).id
                assigned_tags.append(tag_name)
            except Exception as e:
                logger.error(f"Failed to assign tag '{tag_name}': {e}")
                await self.db.rollback()
                failed_tags.append(tag_name)
                # A ValueError is a name no tag can have; anything else says nothing about the name.
                unread = unread or not isinstance(e, ValueError)
        if replace and failed_tags and (unread or not wanted):
            # important: a tag that could not be read may be one the resource has and is to keep.
            return BulkTagAssignResponse(
                success=False,
                message=f"No tag was changed: {len(failed_tags)} failed",
                assigned_tags=[],
                failed_tags=failed_tags,
            )

        here = self._on_resource(
            request.resource_type, request.resource_id, request.resource_host, request.resource_project
        )
        held = set((await self.db.execute(select(TagAssignment.tag_id).where(here))).scalars().all())
        named = set(wanted.values())
        if replace:
            # A named tag goes as well when it is stored twice, which a node or project allows.
            await self.db.execute(delete(TagAssignment).where(here))
            missing, touched = named, held | named
        else:
            missing, touched = named - held, named - held
        for tag_id in missing:
            self.db.add(TagAssignment(
                tag_id=tag_id,
                resource_type=request.resource_type,
                resource_id=request.resource_id,
                resource_host=request.resource_host,
                resource_project=request.resource_project,
                assigned_by=user_id,
            ))
        await self.db.flush()
        await self._recount(touched)
        await self.db.commit()

        synced = False
        if sync_to_lxd and self.lxd_service and assigned_tags:
            try:
                synced = await self._sync_tags_to_lxd(
                    request.resource_type,
                    request.resource_id,
                    request.resource_host,
                    request.resource_project,
                )
            except Exception as e:
                logger.warning(f"Failed to sync tags to LXD: {e}")
        
        self._invalidate_tag_cache()
        self._invalidate_resource_cache(request.resource_type)
        
        return BulkTagAssignResponse(
            success=len(failed_tags) == 0,
            message=f"Assigned {len(assigned_tags)} tags" + (f", {len(failed_tags)} failed" if failed_tags else ""),
            assigned_tags=assigned_tags,
            failed_tags=failed_tags,
            synced_to_lxd=synced,
        )
    
    async def remove_tag_from_resource(
        self,
        tag_name: str,
        resource_type: str,
        resource_id: str,
        resource_host: Optional[str] = None,
        resource_project: Optional[str] = None,
        sync_to_lxd: bool = True,
    ) -> bool:
        """Remove a single tag from a resource."""
        tag_name = tag_name.lower().strip()

        tag_result = await self.db.execute(
            select(Tag).where(Tag.name == tag_name)
        )
        tag = tag_result.scalar_one_or_none()
        
        if not tag:
            return False
        
        # A node or project may hold the same tag twice, so this removes every row of it.
        removed = await self.db.execute(delete(TagAssignment).where(
            TagAssignment.tag_id == tag.id,
            self._on_resource(resource_type, resource_id, resource_host, resource_project),
        ))
        if removed.rowcount:
            await self._recount({tag.id})
            await self.db.commit()

            if sync_to_lxd and self.lxd_service:
                try:
                    await self._sync_tags_to_lxd(
                        resource_type, resource_id, resource_host, resource_project
                    )
                except Exception as e:
                    logger.warning(f"Failed to sync tags to LXD: {e}")
            
            self._invalidate_tag_cache()
            self._invalidate_resource_cache(resource_type)
            return True
        
        return False
    
    async def set_resource_tags(
        self,
        resource_type: str,
        resource_id: str,
        tags: List[str],
        resource_host: Optional[str] = None,
        resource_project: Optional[str] = None,
        user_id: Optional[str] = None,
        sync_to_lxd: bool = True,
    ) -> BulkTagAssignResponse:
        """Replace a resource's tags with exactly `tags`."""
        answer = await self._write_tags(
            BulkTagAssignRequest(
                tags=tags,
                resource_type=resource_type,
                resource_id=resource_id,
                resource_host=resource_host,
                resource_project=resource_project,
            ),
            user_id,
            sync_to_lxd,
            replace=True,
        )
        if answer.assigned_tags or answer.failed_tags:
            return answer

        # No tags left: clear the LXD copy too.
        synced = False
        if sync_to_lxd and self.lxd_service:
            try:
                synced = await self._sync_tags_to_lxd(
                    resource_type, resource_id, resource_host, resource_project
                )
            except Exception as e:
                logger.warning(f"Failed to sync tags to LXD: {e}")
        
        self._invalidate_resource_cache(resource_type)

        return BulkTagAssignResponse(
            success=True,
            message="All tags removed",
            assigned_tags=[],
            synced_to_lxd=synced,
        )
    
    async def get_resource_tags(
        self,
        resource_type: str,
        resource_id: str,
        resource_host: Optional[str] = None,
        resource_project: Optional[str] = None,
    ) -> ResourceTagsResponse:
        """A resource's tags, as a list and grouped by category."""
        query = (
            select(TagAssignment)
            .options(selectinload(TagAssignment.tag).selectinload(Tag.category))
            .where(
                and_(
                    TagAssignment.resource_type == resource_type,
                    TagAssignment.resource_id == resource_id,
                    TagAssignment.resource_host == resource_host,
                    TagAssignment.resource_project == resource_project,
                )
            )
        )
        
        result = await self.db.execute(query)
        assignments = result.scalars().all()
        
        tags = [a.tag.name for a in assignments if a.tag]
        grouped = self.group_tags(tags)
        
        return ResourceTagsResponse(
            resource_type=resource_type,
            resource_id=resource_id,
            resource_host=resource_host,
            resource_project=resource_project,
            tags=tags,
            grouped=grouped,
        )
    
    # ============================================
    # User Visibility Settings
    # ============================================
    
    async def get_user_visibility(self, user_id: str) -> Optional[UserTagVisibility]:
        result = await self.db.execute(
            select(UserTagVisibility).where(UserTagVisibility.user_id == user_id)
        )
        return result.scalar_one_or_none()
    
    async def get_user_visibility_response(self, user_id: str) -> UserTagVisibilityResponse:
        """The user's visibility settings, or the show-all defaults when none are stored."""
        visibility = await self.get_user_visibility(user_id)
        
        if visibility:
            return UserTagVisibilityResponse(
                user_id=visibility.user_id,
                visibility_mode=visibility.visibility_mode,
                visible_categories=visibility.visible_categories or [],
                visible_tags=visibility.visible_tags or [],
                hidden_categories=visibility.hidden_categories or [],
                hidden_tags=visibility.hidden_tags or [],
                default_filter_tags=visibility.default_filter_tags or [],
                updated_at=visibility.updated_at,
            )
        
        return UserTagVisibilityResponse(
            user_id=user_id,
            visibility_mode="all",
            visible_categories=[],
            visible_tags=[],
            hidden_categories=[],
            hidden_tags=[],
            default_filter_tags=[],
            updated_at=datetime.now(timezone.utc),
        )
    
    async def update_user_visibility(
        self,
        user_id: str,
        settings: UserTagVisibilitySettings,
    ) -> UserTagVisibilityResponse:
        visibility = await self.get_user_visibility(user_id)

        if visibility:
            visibility.visibility_mode = settings.visibility_mode
            visibility.visible_categories = settings.visible_categories
            visibility.visible_tags = settings.visible_tags
            visibility.hidden_categories = settings.hidden_categories
            visibility.hidden_tags = settings.hidden_tags
            visibility.default_filter_tags = settings.default_filter_tags
        else:
            visibility = UserTagVisibility(
                user_id=user_id,
                visibility_mode=settings.visibility_mode,
                visible_categories=settings.visible_categories,
                visible_tags=settings.visible_tags,
                hidden_categories=settings.hidden_categories,
                hidden_tags=settings.hidden_tags,
                default_filter_tags=settings.default_filter_tags,
            )
            self.db.add(visibility)
        
        await self.db.commit()
        await self.db.refresh(visibility)
        self._invalidate_tag_cache()
        
        return await self.get_user_visibility_response(user_id)
    
    # ============================================
    # Statistics & Analytics
    # ============================================
    
    async def get_tag_statistics(self) -> TagStatsResponse:
        """Tag totals, counts per category and the ten most used tags, cached."""
        cache_key = "stats:overview"
        cached = self.cache.get("tags", cache_key)
        if cached:
            return TagStatsResponse(**cached)
        tag_generation = get_resource_list_generation(self.cache, "tags")
        
        total_tags = (await self.db.execute(select(func.count(Tag.id)))).scalar() or 0

        total_assignments = (await self.db.execute(select(func.count(TagAssignment.id)))).scalar() or 0

        category_counts = await self.db.execute(
            select(
                TagCategory.prefix,
                func.count(Tag.id).label("count")
            )
            .outerjoin(Tag, Tag.category_id == TagCategory.id)
            .group_by(TagCategory.prefix)
        )
        tags_by_category = {row.prefix: row.count for row in category_counts}
        
        top_tags_query = (
            select(Tag)
            .options(selectinload(Tag.category))
            .order_by(Tag.usage_count.desc())
            .limit(10)
        )
        top_tags_result = await self.db.execute(top_tags_query)
        top_tags = top_tags_result.scalars().all()
        
        top_stats = []
        for tag in top_tags:
            node_count = (await self.db.execute(
                select(func.count(TagAssignment.id))
                .where(and_(TagAssignment.tag_id == tag.id, TagAssignment.resource_type == "node"))
            )).scalar() or 0
            
            project_count = (await self.db.execute(
                select(func.count(TagAssignment.id))
                .where(and_(TagAssignment.tag_id == tag.id, TagAssignment.resource_type == "project"))
            )).scalar() or 0
            
            instance_count = (await self.db.execute(
                select(func.count(TagAssignment.id))
                .where(and_(TagAssignment.tag_id == tag.id, TagAssignment.resource_type == "instance"))
            )).scalar() or 0
            
            top_stats.append(TagStatistics(
                tag_name=tag.name,
                display_name=tag.display_name,
                category=tag.category.prefix if tag.category else None,
                color=tag.color or (tag.category.color if tag.category else "#6b7280"),
                node_count=node_count,
                project_count=project_count,
                instance_count=instance_count,
                total_usage=tag.usage_count,
            ))
        
        categories = await self.list_categories()

        response = TagStatsResponse(
            total_tags=total_tags,
            total_assignments=total_assignments,
            categories=categories,
            top_tags=top_stats,
            tags_by_category=tags_by_category,
        )
        
        if get_resource_list_generation(self.cache, "tags") == tag_generation:
            self.cache.set("tags", cache_key, response.model_dump(), ttl=CACHE_TTL_STATS)
        else:
            logger.info("Not caching tag statistics: tag data changed during the read")
        
        return response
    
    # ============================================
    # LXD Sync
    # ============================================
    
    async def _sync_tags_to_lxd(
        self,
        resource_type: str,
        resource_id: str,
        resource_host: Optional[str] = None,
        resource_project: Optional[str] = None,
    ) -> bool:
        """Write the resource's tags from PostgreSQL to its LXD `user.tags` config."""
        if not self.lxd_service:
            return False

        resource_tags = await self.get_resource_tags(
            resource_type, resource_id, resource_host, resource_project
        )
        tags_str = ",".join(resource_tags.tags)
        host = self._tag_cluster(resource_type, resource_id, resource_host)

        def _write() -> None:
            client = self._connected(host)
            if resource_type == "node":
                server_data = client.api.get().json()["metadata"]
                config = {**(server_data.get("config") or {}), "user.tags": tags_str}
                client.api.put(json={"config": config})
            elif resource_type == "project":
                project = client.projects.get(safe_segment(resource_id))
                project.config["user.tags"] = tags_str
                project.save()
            elif resource_type == "instance":
                node = client.api.instances[safe_segment(resource_id)]
                params = {'project': resource_project or 'default'}
                instance_data = node.get(params=params).json()['metadata']
                instance_data['config'] = {**(instance_data.get('config') or {}), 'user.tags': tags_str}
                # important: an instance update is asynchronous; LXD answers 202 and does the work
                # afterwards. Returning without the wait would report synced_to_lxd=true for a
                # write that can still fail (instance mid-operation, config rejected), and nothing
                # revisits the discrepancy.
                wait_for_lxd_operation(
                    client, node.put(json=instance_data, params=params), timeout=TAG_OPERATION_WAIT_SECONDS
                )

        def _forget() -> None:
            # The assignments are already saved, so a caller that left must not keep the old lists.
            self._invalidate_tag_cache()
            self._invalidate_resource_cache(resource_type)

        # The tag routes hold the cluster's configuration lock across the save and this write
        # (guard_migration_mutations), so an older tag list cannot land after a newer one.
        try:
            await run_peer_write(
                _write,
                peer=host,
                lane="tags",
                label=f"tags.sync[{host}]",
                timeout=TAG_WRITE_WALL_SECONDS,
                after_cancel=_forget,
            )
            logger.info(f"Synced tags to LXD for {resource_type}:{resource_id}")
            return True
        except HTTPException as refused:
            logger.warning(f"Tags of {resource_type}:{resource_id} were not written to {host}: {refused.detail}")
        except Exception as e:
            cluster_call_error(
                logger, e, host=host, action="writing the tags", noun=resource_type.capitalize(), name=resource_id
            )
        return False

    def _connected(self, host: str) -> Any:
        """Blocking. The cluster's client, or a 503 when it is unreachable."""
        from app.services.lxd_service import require_client

        return require_client(connect_or_get_client(self.lxd_service, host), host)

    @staticmethod
    def _tag_cluster(resource_type: str, resource_id: str, resource_host: Optional[str]) -> str:
        return resource_id if resource_type == "node" else (resource_host or "")

    async def import_tags_from_lxd(
        self,
        resource_type: str,
        resource_id: str,
        resource_host: Optional[str] = None,
        resource_project: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> BulkTagAssignResponse:
        """Import a resource's LXD `user.tags` into PostgreSQL."""
        if not self.lxd_service:
            return BulkTagAssignResponse(
                success=False,
                message="LXD service not available",
                assigned_tags=[],
            )
        
        host = self._tag_cluster(resource_type, resource_id, resource_host)

        def _read() -> str:
            client = self._connected(host)
            config: Dict[str, Any] = {}
            if resource_type == "node":
                config = client.api.get().json()["metadata"].get("config") or {}
            elif resource_type == "project":
                config = client.projects.get(safe_segment(resource_id)).config or {}
            elif resource_type == "instance":
                response = client.api.instances[safe_segment(resource_id)].get(
                    params={'project': resource_project or 'default'}
                )
                config = response.json()['metadata'].get("config") or {}
            return config.get("user.tags") or ""

        try:
            tags_str = await run_peer_read(_read, peer=host, label=f"tags.read[{host}]")
        except Exception as e:
            failure = e if isinstance(e, HTTPException) else cluster_call_error(
                logger, e, host=host, action="reading the tags", noun=resource_type.capitalize(), name=resource_id
            )
            return BulkTagAssignResponse(
                success=False,
                message=f"Failed to get tags from LXD: {failure.detail}",
                assigned_tags=[],
            )
        
        if not tags_str:
            return BulkTagAssignResponse(
                success=True,
                message="No tags found in LXD",
                assigned_tags=[],
            )
        
        tags = [t.strip() for t in tags_str.split(",") if t.strip()]
        
        return await self.assign_tags_to_resource(
            BulkTagAssignRequest(
                tags=tags,
                resource_type=resource_type,
                resource_id=resource_id,
                resource_host=resource_host,
                resource_project=resource_project,
            ),
            user_id=user_id,
            sync_to_lxd=False,  # The tags came from LXD.
        )
    
    # ============================================
    # Helper Methods
    # ============================================
    
    def _tag_to_response(self, tag: Tag) -> TagResponse:
        cat_response = None
        if tag.category:
            cat_response = TagCategoryResponse(
                id=tag.category.id,
                prefix=tag.category.prefix,
                name=tag.category.name,
                description=tag.category.description,
                color=tag.category.color,
                icon=tag.category.icon,
                sort_order=tag.category.sort_order,
                is_active=tag.category.is_active,
                is_system=tag.category.is_system,
                created_at=tag.category.created_at,
                updated_at=tag.category.updated_at,
                tag_count=0,
            )
        
        return TagResponse(
            id=tag.id,
            name=tag.name,
            display_name=tag.display_name,
            description=tag.description,
            color=tag.color or (tag.category.color if tag.category else "#6b7280"),
            category_id=tag.category_id,
            category=cat_response,
            is_system=tag.is_system,
            usage_count=tag.usage_count,
            created_by=tag.created_by,
            created_at=tag.created_at,
            updated_at=tag.updated_at,
        )
    
    async def remove_resource_assignments(
        self,
        resource_type: str,
        resource_id: str,
        resource_host: Optional[str] = None,
        resource_project: Optional[str] = None,
    ) -> int:
        """Remove every tag assignment of a resource, ex; a deleted instance.

        Recomputes usage_count for the affected tags and returns how many there were.
        """
        match = and_(
            TagAssignment.resource_type == resource_type,
            TagAssignment.resource_id == resource_id,
            TagAssignment.resource_host == resource_host,
            TagAssignment.resource_project == resource_project,
        )
        rows = await self.db.execute(select(TagAssignment.tag_id).where(match))
        tag_ids = {row[0] for row in rows.all()}
        if not tag_ids:
            return 0

        await self.db.execute(delete(TagAssignment).where(match))

        await self._recount(tag_ids)

        await self.db.commit()
        self._invalidate_tag_cache()
        self._invalidate_resource_cache(resource_type)
        return len(tag_ids)

    @staticmethod
    def _on_resource(
        resource_type: str, resource_id: str, resource_host: Optional[str], resource_project: Optional[str],
    ) -> Any:
        return and_(
            TagAssignment.resource_type == resource_type,
            TagAssignment.resource_id == resource_id,
            TagAssignment.resource_host == resource_host,
            TagAssignment.resource_project == resource_project,
        )

    async def _recount(self, tag_ids: Iterable[int]) -> None:
        """Set usage_count from the assignments there are, which also corrects any earlier drift."""
        for tag_id in sorted(tag_ids):
            remaining = select(func.count(TagAssignment.id)).where(TagAssignment.tag_id == tag_id).scalar_subquery()
            await self.db.execute(update(Tag).where(Tag.id == tag_id).values(usage_count=remaining))

    def _invalidate_tag_cache(self):
        self.cache.invalidate_tag_cache()

    def _invalidate_resource_cache(self, resource_type: str):
        """Invalidate resource-related caches after tag operations."""
        if resource_type == "project":
            self.cache.invalidate_resource_cache("projects")
        elif resource_type == "instance":
            self.cache.invalidate_instance_cache()
        elif resource_type == "node":
            self.cache.invalidate_capacity_cache()


# ============================================
# Service Factory
# ============================================

async def get_tag_service(
    db: AsyncSession,
    lxd_service=None,
) -> TagService:
    return TagService(db=db, lxd_service=lxd_service)
