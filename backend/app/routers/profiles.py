"""
API Router for Profile operations.
Provides endpoints for managing LXD profiles.
"""

from fastapi import APIRouter, HTTPException, Depends, Query, Header, Response
from typing import Any, Optional, List, Dict
import logging
import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests
from pylxd.exceptions import LXDAPIException
from app.services.lxd.profile_writes import (
    PreconditionFailed,
    ProfileInUse,
    create_profile_sync,
    etags_match,
    delete_profile_sync,
    read_profile_sync,
    update_profile_sync,
)

from app.services.lxd_service import (
    LXDConnectionError,
    LXDService,
    get_lxd_service,
)
from app.core.dependencies import check_read_only_mode, require_tenant, require_partner, AuthenticatedUser
from app.core.database import get_db
from app.core.blocking import (
    BlockingPoolFull,
    BlockingTimeout,
    drain_key,
    run_blocking,
    run_peer_read,
    settle_late_write,
)
from app.core.host_detail import profile_for_tier, profile_list_for_tier
from app.core.lxd_errors import OperationStillRunning, log_lxd_failure, lxd_http_error, lxd_offload_error, lxd_transport_error
from app.core.task_scope import caller_tier
from app.core.org_scope import (
    org_scope_dependency,
    project_is_visible,
    refuse_default_operation,
    verify_cluster_access,
)
from app.services.instance_security_policy import (
    ClusterWritePolicy,
    InstanceSecurityPolicyViolation,
    resolve_cluster_write_policy,
    validate_profile_payload,
    validate_target_project_isolation,
)
from app.services.lxd.project_scope import (
    DEFAULT_PROJECT,
    effective_project,
    list_across_projects,
    list_in_project,
    list_project_configs,
    resolve_owner,
)
from app.services.shared_cluster_audit import (
    CONFIGURATION_LOCK_WAIT_SECONDS,
    serialize_cluster_configuration,
)
from app.core.tenant_visibility import (
    filter_visible_lxd_references,
    tenant_acl_active,
    tenant_may_see_project,
)
from app.core import swr
from app.core.swr import CONFIG_MAX_STALE_SECONDS, Built
from app.core.cache import clear_lists_while_a_write_lands, get_cache_manager, get_resource_list_generation
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession
from app.services.write_audit import audited_write, current_write
from app.core.lxd_path import LXD_NAME_RE, MAX_NAME_LENGTH
from app.services.migration_fence import (
    MigrationFenceConflict,
    assert_project_not_migration_fenced,
)
from app.services.lxd.fanout import (
    DEGRADED_CACHE_TTL,
    LATE_FRESH_SECONDS,
    NodeRead,
    collect,
    complete_reasons,
    gather_clusters,
    unattempted,
)
from app.models.schemas import FanoutReachability

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/profiles",
    tags=["Profiles"],
    dependencies=[Depends(require_tenant()), Depends(org_scope_dependency)],
)

_executor = ThreadPoolExecutor(max_workers=5)
# The list fan-out, on a pool of its own so a slow cluster never holds a write back.
_list_executor = ThreadPoolExecutor(max_workers=10, thread_name_prefix="profile_list")
_PROFILE_MAX_IN_FLIGHT = 5
_PROFILE_MAX_IN_FLIGHT_PER_CLUSTER = 1
_PROFILE_CONTEXT_WALL_SECONDS = 40.0
_PROFILE_WRITE_WALL_SECONDS = 240.0


# LXD refuses almost nothing in a profile name (empty, a slash, "." and ".."); the house rule
# is applied on create so a name the console would not accept is a 422 at the boundary. The
# path routes stay permissive so a profile `lxc` created with another shape is still reachable.
_PATH_NAME_RE = re.compile(r"^[^\s/]+$")

STALE_PROFILE_DETAIL = (
    "This profile changed since you opened it. Reload and apply your change again."
)
DEFAULT_PROFILE_DETAIL = "The default profile cannot be deleted. LXD keeps one in every project."


class ProfileInfo(BaseModel):
    """An LXD profile on one cluster."""
    name: str = Field(..., description="Profile name")
    description: str = Field("", description="Profile description")
    config: Dict[str, str] = Field(default_factory=dict, description="Profile configuration")
    devices: Dict[str, Dict[str, str]] = Field(default_factory=dict, description="Profile devices")
    used_by: List[str] = Field(default_factory=list, description="Instances using this profile")
    node: str = Field(..., description="Cluster where the profile is defined")
    project: str = Field(
        DEFAULT_PROJECT,
        description="LXD project that holds this profile",
    )


class ProfileDetail(ProfileInfo):
    """A single profile as read from the daemon, with the version it was read at."""
    etag: Optional[str] = Field(
        None,
        description=(
            "Opaque version of config, description and devices as LXD holds them. Send it "
            "back as the If-Match header on PUT and a write over someone else's change is "
            "refused with 412."
        ),
    )


class ProfileCreateRequest(BaseModel):
    """Request body for creating a profile."""
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(..., min_length=1, max_length=MAX_NAME_LENGTH, description="Profile name")
    description: str = Field("", description="Profile description")
    config: Dict[str, str] = Field(default_factory=dict, description="Profile configuration")
    devices: Dict[str, Dict[str, str]] = Field(default_factory=dict, description="Profile devices")

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        if not LXD_NAME_RE.fullmatch(v):
            raise ValueError(
                "Name must start with a letter and contain only letters, numbers, dots, "
                "underscores and hyphens"
            )
        return v


class ProfileUpdateRequest(BaseModel):
    """Request body for updating a profile. A map that is sent replaces LXD's whole map."""
    model_config = ConfigDict(extra="forbid", strict=True)

    description: Optional[str] = Field(None, description="Profile description")
    config: Optional[Dict[str, str]] = Field(None, description="Profile configuration")
    devices: Optional[Dict[str, Dict[str, str]]] = Field(None, description="Profile devices")


def _check_path_name(profile_name: str) -> None:
    if profile_name in (".", "..") or not _PATH_NAME_RE.fullmatch(profile_name):
        raise HTTPException(status_code=400, detail="Not a profile name")


def _policy_refusal(exc: InstanceSecurityPolicyViolation) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.as_detail())


def _profile_blocking_refusal(exc: Exception) -> HTTPException:
    if isinstance(exc, BlockingPoolFull):
        # Shed before it started: nothing reached the daemon.
        return HTTPException(
            status_code=503,
            detail="Too many profile operations are running; nothing was changed. Retry shortly.",
        )
    return HTTPException(
        status_code=503,
        detail=(
            "The profile operation is temporarily unavailable. The final daemon state was "
            "not confirmed."
        ),
    )


async def _cluster_write_policy(
    user: AuthenticatedUser,
    host: str,
    db: AsyncSession,
) -> ClusterWritePolicy:
    """Resolve current ownership, refusing closed when the database cannot prove it."""
    try:
        return await resolve_cluster_write_policy(user, host, db)
    except InstanceSecurityPolicyViolation as exc:
        raise _policy_refusal(exc) from exc
    except Exception as exc:
        logger.error("Could not verify write policy for cluster %s: %s", host, type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="Cluster ownership could not be verified. No change was sent.",
        ) from exc


async def _profile_write_target(
    lxd_service: LXDService,
    *,
    host: str,
    requested_project: Optional[str],
    policy: ClusterWritePolicy,
) -> tuple[Any, str]:
    """Resolve and validate the exact project that will own a profile write."""

    def load_client_and_projects() -> tuple[Any, Dict[str, Dict[str, str]]]:
        client = lxd_service.get_client_with_reconnect(host)
        if client is None:
            raise LXDConnectionError(f"Could not connect to {host}")
        return client, list_project_configs(client)

    try:
        client, project_configs = await _run_profile_blocking(
            load_client_and_projects,
            host=host,
            label="scope",
            timeout=_PROFILE_CONTEXT_WALL_SECONDS,
        )
    except (BlockingTimeout, BlockingPoolFull) as exc:
        logger.warning(
            "Could not start or finish profile scope verification on %s: %s",
            host,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="Target project configuration could not be verified. No change was sent.",
        ) from exc

    owner = effective_project("profiles", requested_project, project_configs)
    if not project_is_visible(host, owner):
        raise HTTPException(status_code=403, detail="Access denied to this project")
    # `default`'s profiles shape every instance on the cluster that inherits them.
    refuse_default_operation(host, owner)
    target_config = project_configs.get(owner)
    if target_config is None:
        if requested_project and requested_project != DEFAULT_PROJECT:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"Project '{requested_project}' not found in cluster '{host}'"
                ),
            )
        raise HTTPException(
            status_code=503,
            detail="Target project configuration could not be verified. No change was sent.",
        )
    validate_target_project_isolation(policy, target_config)
    return client, owner


def _invalidate_profile_lists() -> None:
    """A profile write changes the profile list and the `used_by` of what its devices name."""
    cache = get_cache_manager()
    for kind in ("profiles", "networks", "network_acls", "storage_pools", "storage_volumes"):
        cache.invalidate_resource_cache(kind)


async def _run_profile_blocking(
    function: Any,
    *args: Any,
    host: str,
    label: str,
    timeout: float,
    **kwargs: Any,
) -> Any:
    """One bounded profile call, one per cluster, under the caller's cluster-configuration lock.

    important: it answers only once its worker has stopped. A timeout or cancellation cannot stop
    the thread, and the caller must keep the lock until the worker can no longer submit a write
    under the policy decision that preceded it. A call past its wall clock then answers with its
    real outcome (core/blocking.py settle_late_write).
    """
    try:
        return await run_blocking(
            function,
            *args,
            timeout=timeout,
            label=f"profile.{label}[{host}]",
            executor=_executor,
            max_in_flight=_PROFILE_MAX_IN_FLIGHT,
            concurrency_key=host,
            max_in_flight_per_key=_PROFILE_MAX_IN_FLIGHT_PER_CLUSTER,
            **kwargs,
        )
    except BlockingTimeout as exc:
        return await settle_late_write(exc, _executor, host)
    except asyncio.CancelledError:
        await drain_key(_executor, host)
        # The worker ran to its end before the cancellation went on: a profile may have changed.
        _invalidate_profile_lists()
        raise


async def _run_profile_read(function: Any, *args: Any, host: str, label: str) -> Any:
    """One bounded profile read off the event loop, on the shared read pool (core/blocking.py)."""
    return await run_peer_read(function, *args, peer=host, label=label)


def _detail_of(profile_name: str, data: Dict[str, Any], host: str,
               owner: str, etag: Optional[str]) -> "ProfileDetail":
    """The daemon's record as the caller may see it: used_by is filtered to their scope."""
    return ProfileDetail(
        name=data.get("name") or profile_name,
        description=data.get("description") or "",
        config=data.get("config") or {},
        devices=data.get("devices") or {},
        used_by=filter_visible_lxd_references(host, data.get("used_by") or []),
        node=host,
        project=data.get("project") or owner,
        etag=etag,
    )


def _lxd_status(exc: Exception) -> Optional[int]:
    return getattr(getattr(exc, "response", None), "status_code", None)


def _refusal(exc: Exception, profile_name: str) -> HTTPException:
    """The daemon's own refusal as the operator should read it."""
    if isinstance(exc, OperationStillRunning):
        clear_lists_while_a_write_lands(_invalidate_profile_lists)
        return lxd_http_error(exc, "Profile", profile_name)
    status = _lxd_status(exc)
    text = str(exc)
    if status == 412:
        return HTTPException(status_code=412, detail=STALE_PROFILE_DETAIL)
    if status == 403 and "default" in text and "cannot be deleted" in text:
        return HTTPException(status_code=403, detail=DEFAULT_PROFILE_DETAIL)
    if status == 400 and "currently in use" in text:
        return HTTPException(
            status_code=409,
            detail=f"Profile {profile_name} is still in use. Detach it from every instance before deleting it.",
        )
    if status in (400, 404, 409):
        return HTTPException(status_code=status, detail=text)
    # A 200 with an err body is a failed operation (utils.wait_for_lxd_operation raises it).
    return HTTPException(status_code=400, detail=f"The cluster refused the change: {text}")


class ProfileListResponse(FanoutReachability):
    """Response for listing profiles."""
    total: int = Field(..., description="Total number of profiles")
    profiles: List[ProfileInfo] = Field(..., description="List of profiles")
    nodes: List[str] = Field(..., description="Clusters included in this response")


def _fetch_profiles_for_node(
    lxd_service: LXDService, node_name: str, project: Optional[str] = None
) -> NodeRead[ProfileInfo]:
    """One cluster's profiles. Runs in the thread pool.

    With no project asked for, this reads every project on the node; naming one reads the project
    that holds its profiles, which is the project itself only when it sets features.profiles. A
    read that could not cover every project is a partial read; a listing that failed propagates.
    """
    client = lxd_service.get_client_with_reconnect(node_name)
    if client is None:
        # important: unreachable is not empty. Raise so the caller names the node.
        raise LXDConnectionError(f"Could not connect to {node_name}")
    read: NodeRead[ProfileInfo] = NodeRead()
    if project:
        owner = effective_project("profiles", project, list_project_configs(client))
        rows = list_in_project(client, "profiles", owner)
    else:
        rows, complete = list_across_projects(client, "profiles")
        if not complete:
            read.lost("not every project could be read")
    for row in rows:
        read.rows.append(ProfileInfo(
            name=row.get("name") or "",
            description=row.get("description") or "",
            config=row.get("config") or {},
            devices=row.get("devices") or {},
            used_by=row.get("used_by") or [],
            node=node_name,
            project=row.get("project") or DEFAULT_PROJECT,
        ))
    return read


@router.get(
    "",
    response_model=ProfileListResponse,
    summary="List all profiles",
    description="Get a list of all profiles from connected clusters.",
)
async def list_profiles(
    host: Optional[str] = Query(None, description="Filter by a specific cluster"),
    project: Optional[str] = Query(
        None,
        description=(
            "LXD project to read. Omit for every project, each row naming the one that "
            "holds it."
        ),
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    fresh: bool = False,
):
    """List all profiles."""
    if host:
        verify_cluster_access(host)
    cache = get_cache_manager()

    async def build() -> Built:
        nodes_to_query = [host] if host else lxd_service.connection_manager.get_node_names()

        # All clusters in parallel, CLUSTER_WALL_SECONDS each (see fanout.gather_clusters).
        results = await gather_clusters(
            nodes_to_query,
            lambda node_name: _fetch_profiles_for_node(lxd_service, node_name, project),
            executor=_list_executor,
            label="profiles.list",
            memo_key=f"profiles:host={host}:project={project or '*'}",
            generation=lambda: get_resource_list_generation(cache, "profiles"),
        )

        # important: two things make a node absent, and both must be named. A node can fail
        # during the fan-out, or never be asked at all: connection_manager.get_node_names()
        # returns only nodes with a live client, while the fleet is whatever Vault has
        # registered. Naming only the first kind leaves a dead cluster silently missing.
        seeded: List[str] = (
            [] if host else sorted(set(lxd_service.get_node_names()) - set(nodes_to_query))
        )
        fan = collect(
            nodes_to_query, results, noun="profiles", reasons_visible=not tenant_acl_active()
        )
        unreachable_nodes: List[str] = list(seeded)
        unreachable_nodes.extend(fan.unreachable_nodes)
        # important: neither a partial answer nor a cluster this worker never tried is cached
        # (fanout.unattempted); a cluster known to be down is, for a shorter time.
        cacheable = fan.cacheable_despite_outages and not unattempted(
            seeded, lxd_service.connection_manager
        )
        ttl = LATE_FRESH_SECONDS if fan.late_nodes else (DEGRADED_CACHE_TTL if unreachable_nodes else 180)
        all_profiles = fan.rows

        # important: a Partner is scoped by cluster rather than project, and the tenant filter
        # below does not run for it. On a cluster shared with another organization this is the
        # only filter keeping that organization's profile devices out of the Partner's list.
        all_profiles = [
            p for p in all_profiles if project_is_visible(p.node, p.project)
        ]
        # The rows' used_by is held to the same bound as the single read: on a shared cluster
        # the other organization's projects inherit `default` profiles too, and the row feeds
        # the delete confirmation and the "in use by N" reason on the page.
        for p in all_profiles:
            p.used_by = filter_visible_lxd_references(p.node, p.used_by)

        if tenant_acl_active():
            visible_profiles = []
            for profile in all_profiles:
                # Ownership as well as usage: see tenant_may_see_project.
                if not tenant_may_see_project(profile.node, profile.project):
                    continue
                if profile.used_by:
                    visible_profiles.append(profile)
            all_profiles = visible_profiles
        
        response = ProfileListResponse(
            total=len(all_profiles),
            profiles=all_profiles,
            nodes=lxd_service.connection_manager.get_node_names(),
            unreachable_nodes=unreachable_nodes,
            partial_nodes=sorted(fan.partial_nodes),
            late_nodes=fan.late_nodes,
            node_errors=complete_reasons(
                unreachable_nodes, fan.node_errors, partial=fan.partial_nodes, late=fan.late_nodes
            ),
            collected_at=datetime.now(timezone.utc),
        )

        if not cacheable:
            logger.warning("Not caching profiles list: %s", fan.node_errors or "nothing answered, or a cluster is untried")
        return Built(
            value=response,
            body=response.model_dump(),
            fresh_for=ttl if cacheable else None,
            max_stale=None if fan.late_nodes else CONFIG_MAX_STALE_SECONDS,
        )

    try:
        # important: the project belongs in the key. get_scope_cache_key mixes in the cluster scope
        # and the ACL digest but not the query.
        # e1 is the cache body version; bump it when the body changes shape.
        served = await swr.serve(
            cache=cache,
            base_key=f"profiles:list:e1:host={host}:project={project or '*'}",
            fresh=fresh,
            build=build,
            generation=lambda: get_resource_list_generation(cache, "profiles"),
            label="profiles list",
        )
        return profile_list_for_tier(served.as_model(ProfileListResponse), caller_tier())
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing profiles: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/{profile_name}",
    response_model=ProfileDetail,
    summary="Get profile details",
    description=(
        "Get detailed information about a specific profile, with the ETag to send back as "
        "If-Match on an update."
    ),
)
async def get_profile(
    profile_name: str,
    http_response: Response,
    host: str = Query(..., description="Target cluster"),
    project: Optional[str] = Query(
        None, description="LXD project holding the profile (default project when omitted)"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
):
    """Get details for a specific profile."""
    verify_cluster_access(host)
    _check_path_name(profile_name)

    def _read() -> tuple[str, Dict[str, Any], Optional[str]]:
        client = lxd_service.get_client_with_reconnect(host)
        if client is None:
            raise HTTPException(
                status_code=503,
                detail=f"Could not connect to cluster '{host}'",
            )
        owner = resolve_owner(client, "profiles", project)
        if not project_is_visible(host, owner):
            raise HTTPException(status_code=403, detail="Access denied to this profile")
        data, etag = read_profile_sync(client, profile_name, owner)
        return owner, data, etag

    try:
        owner, data, etag = await _run_profile_read(_read, host=host, label=f"profile.read[{host}]")
        used_by = filter_visible_lxd_references(host, data.get("used_by") or [])
        if tenant_acl_active() and not used_by:
            raise HTTPException(status_code=403, detail="Access denied to this profile")
        if etag:
            http_response.headers["ETag"] = etag
        return profile_for_tier(_detail_of(profile_name, data, host, owner, etag), caller_tier())
    except HTTPException:
        # important: let an HTTPException through unchanged. This try raises its own, and the
        # broad handler below would turn a 503 (unreachable cluster) or a 403 (tenant ACL
        # denial) into a 500 or 404.
        raise
    # important: a slow or unreachable cluster is not a missing profile. The broad handler below
    # answers 404, which tells the operator the profile is gone.
    except (BlockingTimeout, BlockingPoolFull) as e:
        logger.warning(f"Profile read on {host} did not finish: {e}")
        raise lxd_offload_error(e, host, "reading the profile")
    except LXDConnectionError as e:
        logger.warning(f"Could not connect to {host} for a profile read: {e}")
        raise HTTPException(status_code=503, detail=f"Could not connect to cluster '{host}'")
    except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
        logger.warning(f"Profile read on {host} failed in transit: {e}")
        raise lxd_transport_error(e, host, "reading the profile")
    except LXDAPIException as e:
        # The daemon's own answer: 404 only when it says the profile is not there. A daemon
        # fault answered as "not found" invites the operator to recreate a profile that exists.
        raise lxd_http_error(e, "Profile", profile_name)
    except Exception as e:
        logger.error(f"Error getting profile {profile_name}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Could not read profile {profile_name}")


@router.post(
    "",
    response_model=dict,
    summary="Create profile",
    description="Create a new profile.",
)
@audited_write("profile.create", "profile", target="request.name", project="project")
async def create_profile(
    request: ProfileCreateRequest,
    host: str = Query(..., description="Target cluster"),
    project: Optional[str] = Query(
        None, description="LXD project holding the profile (default project when omitted)"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Create a new profile."""
    verify_cluster_access(host)
    requested_project = project or DEFAULT_PROJECT
    if not project_is_visible(host, requested_project):
        raise HTTPException(status_code=403, detail="Access denied to this project")
    try:
        async with serialize_cluster_configuration(db, host, wait_seconds=CONFIGURATION_LOCK_WAIT_SECONDS):
            policy = await _cluster_write_policy(user, host, db)
            # Resolve the owner from the same fresh project snapshot whose isolation is
            # admitted. The ownership lock prevents an exclusive decision from racing a new
            # organization binding before the daemon accepts the write.
            client, owner = await _profile_write_target(
                lxd_service,
                host=host,
                requested_project=project,
                policy=policy,
            )
            current_write().project = owner
            for fenced_project in sorted({requested_project, owner}):
                try:
                    await assert_project_not_migration_fenced(
                        cluster_id=host,
                        project=fenced_project,
                        db=db,
                    )
                except MigrationFenceConflict as exc:
                    raise HTTPException(status_code=409, detail=exc.detail) from exc
            validate_profile_payload(
                policy,
                config=request.config,
                devices=request.devices,
            )
            created, etag = await _run_profile_blocking(
                create_profile_sync,
                client,
                owner,
                {
                    "name": request.name,
                    "config": request.config,
                    "devices": request.devices,
                    "description": request.description,
                },
                host=host,
                label="create",
                timeout=_PROFILE_WRITE_WALL_SECONDS,
            )
        
        current_write().succeeded(description=request.description)
        
        # Readers hold a cached list; without this the change is invisible until the TTL.
        _invalidate_profile_lists()
        return {
            "success": True,
            "message": f"Profile {request.name} created successfully",
            "profile": _detail_of(request.name, created, host, owner, etag),
        }
    except HTTPException:
        # important: let an HTTPException through unchanged. This try raises its own, and the
        # broad handler below would turn a 503 (unreachable cluster) or a 403 (tenant ACL
        # denial) into a 500 or 404.
        raise
    except InstanceSecurityPolicyViolation as exc:
        raise _policy_refusal(exc) from exc
    except (BlockingTimeout, BlockingPoolFull) as exc:
        current_write().failed(exc)
        raise _profile_blocking_refusal(exc) from exc
    except Exception as e:
        _log_write_failure(f"Profile create of {request.name} on {host}", e)
        current_write().failed(e)
        raise _write_failure(e, request.name, host)


@router.put(
    "/{profile_name}",
    response_model=dict,
    summary="Update profile",
    description="Update an existing profile.",
)
@audited_write("profile.update", "profile", target="profile_name", project="project")
async def update_profile(
    profile_name: str,
    host: str = Query(..., description="Target cluster"),
    project: Optional[str] = Query(
        None, description="LXD project holding the profile (default project when omitted)"
    ),
    request: ProfileUpdateRequest = ProfileUpdateRequest(),
    if_match: Optional[str] = Header(
        None,
        description=(
            "The etag from the single read. When sent, the write is refused with 412 if the "
            "profile changed since; when omitted the write is unconditional."
        ),
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    user: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Update a profile."""
    verify_cluster_access(host)
    _check_path_name(profile_name)
    changed = [k for k in ("description", "config", "devices") if getattr(request, k) is not None]
    current_write().details.update(changed=changed, etag_checked=bool(if_match))
    requested_project = project or DEFAULT_PROJECT
    if not project_is_visible(host, requested_project):
        raise HTTPException(status_code=403, detail="Access denied to this profile")
    try:
        async with serialize_cluster_configuration(db, host, wait_seconds=CONFIGURATION_LOCK_WAIT_SECONDS):
            policy = await _cluster_write_policy(user, host, db)
            if policy.requires_safe_allowlist and not if_match:
                raise HTTPException(
                    status_code=428,
                    detail={
                        "code": "profile_precondition_required",
                        "message": "Reload this profile and send its ETag before changing it.",
                        "violations": [],
                    },
                )
            client, owner = await _profile_write_target(
                lxd_service,
                host=host,
                requested_project=project,
                policy=policy,
            )
            current_write().project = owner
            for fenced_project in sorted({requested_project, owner}):
                try:
                    await assert_project_not_migration_fenced(
                        cluster_id=host,
                        project=fenced_project,
                        db=db,
                    )
                except MigrationFenceConflict as exc:
                    raise HTTPException(status_code=409, detail=exc.detail) from exc
            if policy.requires_safe_allowlist:
                current, current_etag = await _run_profile_blocking(
                    read_profile_sync,
                    client,
                    profile_name,
                    owner,
                    host=host,
                    label="read-before-update",
                    timeout=_PROFILE_CONTEXT_WALL_SECONDS,
                )
                if not current_etag:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "profile_precondition_unavailable",
                            "message": (
                                "The cluster did not provide a profile ETag, so this "
                                "shared-cluster change cannot be applied safely."
                            ),
                            "violations": [],
                        },
                    )
                if if_match and not etags_match(if_match, current_etag):
                    raise PreconditionFailed(profile_name)
                final_config = (
                    request.config
                    if request.config is not None
                    else current.get("config") or {}
                )
                final_devices = (
                    request.devices
                    if request.devices is not None
                    else current.get("devices") or {}
                )
                validate_profile_payload(
                    policy,
                    config=final_config,
                    devices=final_devices,
                )
            written, etag = await _run_profile_blocking(
                update_profile_sync,
                client,
                profile_name,
                owner,
                config=request.config,
                devices=request.devices,
                description=request.description,
                if_match=if_match,
                host=host,
                label="update",
                timeout=_PROFILE_WRITE_WALL_SECONDS,
            )
        
        current_write().succeeded()
        
        # Readers hold a cached list; without this the change is invisible until the TTL.
        _invalidate_profile_lists()
        return {
            "success": True,
            "message": f"Profile {profile_name} updated successfully",
            "profile": _detail_of(profile_name, written, host, owner, etag),
        }
    except HTTPException:
        # important: let an HTTPException through unchanged. This try raises its own, and the
        # broad handler below would turn a 503 (unreachable cluster) or a 403 (tenant ACL
        # denial) into a 500 or 404.
        raise
    except InstanceSecurityPolicyViolation as exc:
        raise _policy_refusal(exc) from exc
    except (BlockingTimeout, BlockingPoolFull) as exc:
        current_write().failed(exc)
        raise _profile_blocking_refusal(exc) from exc
    except Exception as e:
        _log_write_failure(f"Profile update of {profile_name} on {host}", e)
        current_write().failed(e)
        raise _write_failure(e, profile_name, host)


@router.delete(
    "/{profile_name}",
    response_model=dict,
    summary="Delete profile",
    description="Delete a profile.",
)
@audited_write("profile.delete", "profile", target="profile_name", project="project")
async def delete_profile(
    profile_name: str,
    host: str = Query(..., description="Target cluster"),
    project: Optional[str] = Query(
        None, description="LXD project holding the profile (default project when omitted)"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    _rbac: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Delete a profile."""
    verify_cluster_access(host)
    _check_path_name(profile_name)
    # important: refused before the in-use preflight. Every project's default profile is in
    # use, so the preflight would answer "used by N instances" for a profile the daemon keeps
    # regardless, and the API would disagree with the row menu's reason.
    if profile_name == "default":
        raise HTTPException(status_code=403, detail=DEFAULT_PROFILE_DETAIL)
    requested_project = project or DEFAULT_PROJECT
    if not project_is_visible(host, requested_project):
        raise HTTPException(status_code=403, detail="Access denied to this profile")

    def _resolve_delete_target() -> tuple[Any, str]:
        client = lxd_service.get_client_with_reconnect(host)
        if client is None:
            raise HTTPException(
                status_code=503,
                detail=f"Could not connect to cluster '{host}'",
            )
        return client, resolve_owner(client, "profiles", project)

    try:
        async with serialize_cluster_configuration(db, host, wait_seconds=CONFIGURATION_LOCK_WAIT_SECONDS):
            client, owner = await _run_profile_blocking(
                _resolve_delete_target,
                host=host,
                label="delete-scope",
                timeout=_PROFILE_CONTEXT_WALL_SECONDS,
            )
            current_write().project = owner
            if not project_is_visible(host, owner):
                raise HTTPException(status_code=403, detail="Access denied to this profile")
            refuse_default_operation(host, owner)
            for fenced_project in sorted({requested_project, owner}):
                try:
                    await assert_project_not_migration_fenced(
                        cluster_id=host,
                        project=fenced_project,
                        db=db,
                    )
                except MigrationFenceConflict as exc:
                    raise HTTPException(status_code=409, detail=exc.detail) from exc
            current, _etag = await _run_profile_blocking(
                read_profile_sync,
                client,
                profile_name,
                owner,
                host=host,
                label="read-before-delete",
                timeout=_PROFILE_CONTEXT_WALL_SECONDS,
            )
            visible_used_by = filter_visible_lxd_references(host, current.get("used_by") or [])
            await _run_profile_blocking(
                delete_profile_sync,
                client,
                profile_name,
                owner,
                visible_used_by,
                host=host,
                label="delete",
                timeout=_PROFILE_WRITE_WALL_SECONDS,
            )
        
        current_write().succeeded()
        
        # Readers hold a cached list; without this the change is invisible until the TTL.
        _invalidate_profile_lists()
        return {
            "success": True,
            "message": f"Profile {profile_name} deleted successfully"
        }
    except HTTPException:
        # important: let an HTTPException through unchanged. This try raises its own, and the
        # broad handler below would turn a 503 (unreachable cluster) or a 403 (tenant ACL
        # denial) into a 500 or 404.
        raise
    except (BlockingTimeout, BlockingPoolFull) as exc:
        logger.warning(f"Profile delete on {host} did not finish: {exc}")
        current_write().failed(exc)
        if isinstance(exc, BlockingTimeout):
            # The delete may still land after this answer; clear the list once the worker ends.
            exc.when_finished(_invalidate_profile_lists)
        raise _profile_blocking_refusal(exc) from exc
    except Exception as e:
        _log_write_failure(f"Profile delete of {profile_name} on {host}", e)
        current_write().failed(e)
        raise _write_failure(e, profile_name, host)


def _log_write_failure(what: str, exc: Exception) -> None:
    """Log a failed profile write at the level _write_failure's answer deserves.

    A stale precondition and the in-use guard are refusals the caller gets as 412 and 409, so
    they are WARNING like a daemon refusal; log_lxd_failure decides the rest.
    """
    if isinstance(exc, (PreconditionFailed, ProfileInUse)):
        logger.warning(f"{what} was refused: {exc}")
    else:
        log_lxd_failure(logger, what, exc)


def _write_failure(exc: Exception, profile_name: str, host: str) -> HTTPException:
    """What a failed profile write answers: the daemon's refusal, the precondition, the
    in-use guard, or a transport failure, each with its own status and sentence."""
    if isinstance(exc, PreconditionFailed):
        return HTTPException(status_code=412, detail=STALE_PROFILE_DETAIL)
    if isinstance(exc, ProfileInUse):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, LXDAPIException):
        return _refusal(exc, profile_name)
    if isinstance(exc, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
        # With Retry mounted a read timeout surfaces as ConnectionError (see instances.py).
        return HTTPException(
            status_code=504,
            detail=(
                f"{host} did not finish the change in time. It may still be applying, so "
                "refresh the profile before retrying."
            ),
        )
    return HTTPException(status_code=500, detail=str(exc))
