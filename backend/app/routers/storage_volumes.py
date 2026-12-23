"""
API Router for Storage Volume operations.
Provides endpoints for managing LXD storage volumes.
"""

from fastapi import APIRouter, HTTPException, Depends, Path, Query, Body
import asyncio
from typing import Any, Callable, Dict, List, Literal, Optional, Set, Tuple
import logging
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

from pylxd.exceptions import LXDAPIException

from app.services.lxd.exceptions import LXDConnectionError
from app.services.lxd.fanout import (
    DEGRADED_CACHE_TTL,
    LATE_FRESH_SECONDS,
    NodeRead,
    collect,
    complete_reasons,
    gather_clusters,
    unattempted,
)
from app.services.lxd.project_scope import (
    ALL_PROJECTS_READ_TIMEOUT,
    DEFAULT_PROJECT,
    list_pool_volumes,
    resolve_owner,
)
from app.models.schemas import FanoutReachability
from app.services.lxd_service import (
    LXDService,
    get_lxd_service,
    require_client,
)
from app.core.dependencies import check_read_only_mode, require_tenant, require_partner, AuthenticatedUser
from app.core.host_detail import volume_for_tier, volume_list_for_tier
from app.core.task_scope import caller_tier
from app.services.orcahub_webhook import schedule_orcahub_event
from app.core.org_scope import (
    org_scope_dependency,
    project_is_visible,
    refuse_default_operation,
    verify_cluster_access,
)
from urllib.parse import unquote
from app.core.blocking import run_peer_read, run_peer_write
from app.core.lxd_errors import audit_error_code, cluster_call_error
from app.core.lxd_names import (
    LXD_NAME_PATTERN,
    LXD_VOLUME_NAME_DESCRIPTION,
    LXD_VOLUME_NAME_PATTERN,
)
from app.core.tenant_visibility import (
    filter_visible_lxd_references,
    parse_lxd_reference,
    tenant_acl_active,
)
from app.core.cache import clear_lists_while_a_write_lands, get_cache_manager, get_resource_list_generation
from pydantic import BaseModel, Field
from app.services.write_audit import audited_write, current_write
from app.core.lxd_path import safe_segment
from app.services.lxd.lazy_client import connect_or_get_client
from app.services.lxd.utils import normalize_cluster_member, wait_for_lxd_operation, write_timeout
from app.core.database import get_db
from app.core import swr
from app.core.swr import CONFIG_MAX_STALE_SECONDS, Built
from app.services.shared_cluster_audit import (
    CONFIGURATION_LOCK_WAIT_SECONDS,
    serialize_cluster_configuration,
)
from app.services.migration_fence import (
    MigrationFenceConflict,
    assert_project_not_migration_fenced,
)
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# LXD may answer a volume write with an operation, and a large pool can take a while to finish one.
VOLUME_WRITE_WAIT_SECONDS = 60
VOLUME_WRITE_WALL_SECONDS = 180.0

router = APIRouter(
    prefix="/storage/volumes",
    tags=["Storage Volumes"],
    dependencies=[Depends(require_tenant()), Depends(org_scope_dependency)],
)

_executor = ThreadPoolExecutor(max_workers=5)


# The volume types LXD defines, as a closed vocabulary because the set is finite and known.
#
# important: a request-boundary guard. pylxd interpolates `volume_type`, `volume_name` and `pool`
# into the LXD request path by concatenation and escapes nothing, so a `?` ends the path early and
# `requests` collapses `..`; `pool` also arrives as a query parameter, which carries `/` verbatim.
# As in core/lxd_names.py, the name is refused at the boundary, before any cluster is contacted.
VolumeType = Literal["custom", "container", "virtual-machine", "image"]


class StorageVolumeInfo(BaseModel):
    """A storage volume on one cluster."""
    name: str = Field(..., description="Volume name")
    type: str = Field(..., description="Volume type")
    pool: str = Field(..., description="Storage pool name")
    description: str = Field("", description="Volume description")
    config: Dict[str, str] = Field(default_factory=dict, description="Volume configuration")
    used_by: List[str] = Field(default_factory=list, description="Resources using this volume")
    node: str = Field("", description="Cluster where the volume is defined")
    content_type: str = Field("", description="Content type")
    project: str = Field(DEFAULT_PROJECT, description="Project that holds the volume")
    location: Optional[str] = Field(
        "",
        description="Cluster member that holds the volume; empty for a shared pool or a single host, null for a Tenant",
    )


class StorageVolumeCreateRequest(BaseModel):
    """Request body for creating a storage volume."""
    name: str = Field(
        ..., pattern=LXD_VOLUME_NAME_PATTERN, description=f"Volume name. {LXD_VOLUME_NAME_DESCRIPTION}"
    )
    pool: str = Field(
        ..., pattern=LXD_VOLUME_NAME_PATTERN, description=f"Storage pool. {LXD_VOLUME_NAME_DESCRIPTION}"
    )
    type: VolumeType = Field("custom", description="Volume type")
    description: str = Field("", description="Volume description")
    config: Dict[str, str] = Field(default_factory=dict, description="Volume configuration")
    content_type: str = Field("filesystem", description="Content type")


class StorageVolumeListResponse(FanoutReachability):
    """Response for listing storage volumes."""
    total: int = Field(..., description="Total number of volumes")
    volumes: List[StorageVolumeInfo] = Field(..., description="List of storage volumes")
    nodes: List[str] = Field(..., description="Clusters included in this response")


def _volume_node(client, pool: str, volume_type: str, volume_name: str):
    """The raw API node for one volume, so a project or a member can be named on the call."""
    return client.api["storage-pools"][safe_segment(pool)]["volumes"][safe_segment(volume_type)][safe_segment(volume_name)]


def _address_params(project: Optional[str], location: Optional[str]) -> Dict[str, str]:
    """Query parameters that address a volume outside the default project or on one member.

    Every list row carries `project` and `location` (the volumes of a per-member pool exist
    once per member, and other projects hold their own). A detail, update or delete that names
    only (pool, type, name) would land on the default project's copy, so callers pass the row's
    own values back.
    """
    params: Dict[str, str] = {}
    if project and project != DEFAULT_PROJECT:
        params["project"] = project
    if location:
        params["target"] = location
    return params


def _pool_names(client, pool_filter: Optional[str]) -> List[str]:
    """The pools to read, from one recursion=0 listing (or the filter alone)."""
    if pool_filter:
        return [pool_filter]
    response = client.api.storage_pools.get(
        params={"recursion": 0}, timeout=ALL_PROJECTS_READ_TIMEOUT
    )
    names: List[str] = []
    for entry in response.json().get("metadata") or []:
        if isinstance(entry, str):
            # The URL carries the name percent-escaped; safe_segment escapes it again later.
            names.append(unquote(entry.rstrip("/").rsplit("/", 1)[-1].split("?")[0]))
        elif isinstance(entry, dict) and entry.get("name"):
            names.append(entry["name"])
    return names


def _fetch_volumes_for_node(
    lxd_service: LXDService, node_name: str, pool_filter: Optional[str]
) -> NodeRead[StorageVolumeInfo]:
    """Every volume on one cluster, one request per pool. Runs in the thread pool.

    pylxd's collection manager is not used: it lists at recursion 0 in the default project and
    syncs every volume one request at a time, and on a clustered host a per-member pool lists
    its volumes as `.../volumes/custom/backups?target=member-a`, which that sync cannot read.
    Every project is read, and a pool that cannot be read is named rather than skipped.
    """
    client = lxd_service.connection_manager.get_client(node_name)
    if client is None:
        # important: unreachable is not empty. Raise so the caller names the node.
        raise LXDConnectionError(f"Could not connect to {node_name}")
    read: NodeRead[StorageVolumeInfo] = NodeRead()
    for pool_name in _pool_names(client, pool_filter):
        try:
            rows, complete = list_pool_volumes(client, pool_name)
        except LXDAPIException as exc:
            # Only LXD's own refusal is a per-pool problem; a transport error means the rest
            # of the cluster cannot be read either and is classified by the caller.
            read.lost(f"pool {pool_name}: LXD answered {getattr(exc.response, 'status_code', '?')}: "
                      f"{' '.join(str(exc).split())[:200]}")
            continue
        if not complete:
            read.lost(f"pool {pool_name}: not every project could be read")
        for row in rows:
            try:
                read.rows.append(StorageVolumeInfo(
                    name=row.get("name") or "",
                    type=row.get("type") or "",
                    pool=pool_name,
                    description=row.get("description") or "",
                    config=row.get("config") or {},
                    used_by=row.get("used_by") or [],
                    content_type=row.get("content_type") or "",
                    node=node_name,
                    project=row.get("project") or DEFAULT_PROJECT,
                    location=normalize_cluster_member(row.get("location")) or "",
                ))
            except Exception as exc:  # noqa: BLE001 - one malformed row is named, not fatal
                read.lost(f"volume {row.get('name', '?')} in pool {pool_name}: {type(exc).__name__}")
    return read


def _invalidate_volume_lists() -> None:
    """A volume write changes the volume list and the pool rows that count and list it."""
    cache = get_cache_manager()
    # One family per call: some cache stand-ins accept a single kind.
    for kind in ("storage_volumes", "storage_pools", "storage_pool_resources"):
        cache.invalidate_resource_cache(kind)


def _connected_owner(lxd_service: LXDService, host: str, project: Optional[str]) -> Tuple[Any, str]:
    """The cluster's client and the project that holds `project`'s volumes. Blocking.

    A project without its own volumes keeps them in `default`, as LXD does.
    """
    client = require_client(connect_or_get_client(lxd_service, host), host)
    return client, resolve_owner(client, "storage-volumes", project)


async def _run_volume_write(function: Callable[..., Any], *args: Any, host: str, label: str) -> Any:
    """One bounded volume write off the event loop, under the caller's cluster-configuration lock."""
    return await run_peer_write(
        function,
        *args,
        peer=host,
        lane="storage_volume",
        label=f"{label}[{host}]",
        timeout=VOLUME_WRITE_WALL_SECONDS,
        after_cancel=_invalidate_volume_lists,
    )


async def _volume_write_target(
    lxd_service: LXDService, host: str, project: Optional[str], db: AsyncSession
) -> Tuple[Any, str]:
    """The client and owning project of a volume write, once this caller may change volumes there.

    Call it under the cluster-configuration lock: the write that follows relies on this answer.
    """
    client, owner = await _run_volume_write(
        _connected_owner, lxd_service, host, project, host=host, label="storage_volume.scope"
    )
    if not project_is_visible(host, owner):
        raise HTTPException(status_code=403, detail="Access denied to this project")
    current_write().project = owner
    # `default` is view only where another party holds the cluster.
    refuse_default_operation(host, owner)
    for fenced_project in sorted({project or DEFAULT_PROJECT, owner}):
        try:
            await assert_project_not_migration_fenced(cluster_id=host, project=fenced_project, db=db)
        except MigrationFenceConflict as exc:
            raise HTTPException(status_code=409, detail=exc.detail) from exc
    return client, owner


# The loop keeps only weak references to tasks.
_announcing: Set["asyncio.Task[None]"] = set()


def _announce(addon_event: str, orcahub_event: str, host: str, owner: str, volume_name: str) -> None:
    """Tell subscribed add-ons and OrcaHub about a volume that was created or deleted.

    Volumes have no operation in the integrations proxy vocabulary, so this router is the only
    source of their events. Scheduled, not awaited: the change is on the cluster, so a caller that
    leaves now neither takes the event with it nor makes the cancelled path send it twice.
    """
    from app.services.webhooks.emitter import emit_resource_event

    async def _emit() -> None:
        await emit_resource_event(
            event_type=addon_event,
            cluster_id=host,
            resource_type="volume",
            resource_name=volume_name,
            project=owner,
        )

    schedule_orcahub_event(orcahub_event, host, owner, volume_name, resource_type="VOLUME")
    task = asyncio.create_task(_emit())
    _announcing.add(task)
    task.add_done_callback(_announcing.discard)


@router.get(
    "",
    response_model=StorageVolumeListResponse,
    summary="List all storage volumes",
    description="Get a list of all storage volumes from connected clusters.",
)
async def list_storage_volumes(
    host: Optional[str] = Query(
        None,
        pattern=LXD_NAME_PATTERN,
        description="Filter by a specific cluster",
    ),
    pool: Optional[str] = Query(None, pattern=LXD_VOLUME_NAME_PATTERN, description="Filter by storage pool"),
    lxd_service: LXDService = Depends(get_lxd_service),
    fresh: bool = False,
):
    """List all storage volumes."""
    if host:
        verify_cluster_access(host)
    # 180 s soft TTL (60 s when a cluster is down), then served for SWR_MAX_STALE_SECONDS while
    # one background read replaces it.
    cache = get_cache_manager()

    async def build() -> Built:
        nodes_to_query = [host] if host else lxd_service.connection_manager.get_node_names()
        
        # Fetch volumes from all nodes in parallel, at most CLUSTER_WALL_SECONDS each. A cluster
        # still reading then is named late and finishes in the background; see
        # fanout.gather_clusters.
        results = await gather_clusters(
            nodes_to_query,
            lambda node_name: _fetch_volumes_for_node(lxd_service, node_name, pool),
            executor=_executor,
            label="storage_volumes.list",
            memo_key=f"storage_volumes:host={host}:pool={pool}",
            generation=lambda: get_resource_list_generation(cache, "storage_volumes"),
        )
        
        # important: two things make a node absent, and both must be named. A node can fail
        # during the fan-out, or never be asked at all, because
        # connection_manager.get_node_names() returns only nodes with a live client while the
        # fleet is whatever Vault has registered. Naming only the first hides a dead cluster.
        seeded: List[str] = (
            [] if host else sorted(set(lxd_service.get_node_names()) - set(nodes_to_query))
        )
        unreachable_nodes: List[str] = list(seeded)
        fan = collect(
            nodes_to_query, results, noun="storage volumes", reasons_visible=not tenant_acl_active()
        )
        unreachable_nodes.extend(fan.unreachable_nodes)
        # important: the rows span every project, and a Partner is scoped by cluster rather than
        # project. On a cluster bound to two organizations this keeps one organization's volumes
        # out of the other's console. The cache key already carries the bound
        # (get_scope_cache_key), so the cached body is per scope.
        all_volumes = [v for v in fan.rows if project_is_visible(v.node, v.project)]
        # important: the seeding names two kinds of cluster, and only one of them may be
        # cached. A cluster this worker tried and found down is a correct answer, cached with a
        # shorter TTL so recovery shows within the healer's cadence. A cluster this worker has
        # never tried, registered seconds ago, must not be: the cache is shared by every worker,
        # and the one that did connect it would serve "unreachable" for the whole TTL. See
        # fanout.unattempted.
        cacheable = fan.cacheable_despite_outages and not unattempted(
            seeded, lxd_service.connection_manager
        )
        if fan.late_nodes:
            # Remembered briefly: the late read's own completion schedules the rebuild that
            # brings its rows in, and this keeps every other poll off the clusters meanwhile.
            ttl = LATE_FRESH_SECONDS
        elif unreachable_nodes:
            ttl = DEGRADED_CACHE_TTL
        else:
            ttl = 180

        # used_by is held to the caller's bound for every role; only a tenant loses the row
        # when nothing they may see uses it.
        for volume in all_volumes:
            volume.used_by = filter_visible_lxd_references(volume.node, volume.used_by)

        if tenant_acl_active():
            all_volumes = [volume for volume in all_volumes if volume.used_by]
        
        response = StorageVolumeListResponse(
            total=len(all_volumes),
            volumes=all_volumes,
            nodes=lxd_service.connection_manager.get_node_names(),
            unreachable_nodes=unreachable_nodes,
            partial_nodes=fan.partial_nodes,
            late_nodes=fan.late_nodes,
            node_errors=complete_reasons(
                unreachable_nodes, fan.node_errors, partial=fan.partial_nodes, late=fan.late_nodes
            ),
            collected_at=datetime.now(timezone.utc),
        )
        
        # important: cache neither an outage nor a partial answer, or a cluster that failed its
        # listing would be cached as "no volumes".
        if not cacheable:
            logger.warning("Not caching storage volumes list: %s", fan.node_errors or "nothing answered, or a cluster is untried")
        return Built(
            value=response,
            body=response.model_dump(),
            fresh_for=ttl if cacheable else None,
            max_stale=None if fan.late_nodes else CONFIG_MAX_STALE_SECONDS,
        )

    try:
        served = await swr.serve(
            cache=cache,
            base_key=f"storage_volumes:list:e1:host={host}:pool={pool}",
            fresh=fresh,
            build=build,
            generation=lambda: get_resource_list_generation(cache, "storage_volumes"),
            label="storage volumes list",
        )
        return volume_list_for_tier(served.as_model(StorageVolumeListResponse), caller_tier())
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing storage volumes: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get(
    "/{volume_type}/{volume_name}",
    response_model=StorageVolumeInfo,
    summary="Get storage volume details",
    description="Get detailed information about a specific storage volume.",
)
async def get_storage_volume(
    volume_type: VolumeType,
    volume_name: str = Path(
        ..., pattern=LXD_VOLUME_NAME_PATTERN, description=LXD_VOLUME_NAME_DESCRIPTION
    ),
    host: str = Query(..., pattern=LXD_NAME_PATTERN, description="Target cluster"),
    pool: str = Query(..., pattern=LXD_VOLUME_NAME_PATTERN, description="Storage pool name"),
    project: Optional[str] = Query(
        None, pattern=LXD_NAME_PATTERN, description="Project that holds the volume (the row's project)"
    ),
    location: Optional[str] = Query(
        None, pattern=LXD_NAME_PATTERN, description="Cluster member that holds it (the row's location)"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
):
    """Get details for a specific storage volume."""
    verify_cluster_access(host)
    if not project_is_visible(host, project or DEFAULT_PROJECT):
        raise HTTPException(status_code=403, detail="Access denied to this project")
    if caller_tier() == "tenant":
        # important: a per-member pool answers only from the member holding the volume, so a
        # Tenant's ?location= would turn 200 against 404 into a way to find the member. An
        # untargeted read reaches the holder when the name is unique.
        location = None

    def _read() -> Dict[str, Any]:
        client = require_client(connect_or_get_client(lxd_service, host), host)
        return _volume_node(client, pool, volume_type, volume_name).get(
            params=_address_params(project, location) or None
        ).json().get("metadata") or {}

    try:
        row = await run_peer_read(_read, peer=host, label=f"storage_volume.read[{host}]")
        used_by = filter_visible_lxd_references(host, row.get("used_by") or [])
        if tenant_acl_active() and not used_by:
            raise HTTPException(status_code=403, detail="Access denied to this storage volume")
        
        loc = row.get("location") or ""
        return volume_for_tier(StorageVolumeInfo(
            name=row.get("name") or volume_name,
            type=row.get("type") or volume_type,
            pool=pool,
            description=row.get("description") or "",
            config=row.get("config") or {},
            used_by=used_by,
            content_type=row.get("content_type") or "",
            node=host,
            project=row.get("project") or project or DEFAULT_PROJECT,
            location="" if loc == "none" else loc,
        ), caller_tier())
    except HTTPException:
        raise
    except Exception as e:
        raise cluster_call_error(
            logger, e, host=host, action="reading the storage volume", noun="Storage volume", name=volume_name
        ) from None


@router.post(
    "",
    response_model=dict,
    summary="Create storage volume",
    description="Create a new storage volume.",
)
@audited_write("storage.volume.create", "storage_volume", target="request.name", project="project")
async def create_storage_volume(
    request: StorageVolumeCreateRequest,
    host: str = Query(..., pattern=LXD_NAME_PATTERN, description="Target cluster"),
    project: Optional[str] = Query(
        None, pattern=LXD_NAME_PATTERN, description="Project to create the volume in (default: default)"
    ),
    location: Optional[str] = Query(
        None, pattern=LXD_NAME_PATTERN, description="Cluster member to create it on, for a per-member pool"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    _rbac: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Create a new storage volume.

    The volume is created in the named project, or in `default` when no project is given or the
    named project has no volumes of its own.
    """
    verify_cluster_access(host)
    requested_project = project or DEFAULT_PROJECT
    if not project_is_visible(host, requested_project):
        raise HTTPException(status_code=403, detail="Access denied to this project")
    current_write().details.update(pool=request.pool, type=request.type, content_type=request.content_type)

    def _create(client: Any, owner: str) -> Dict[str, Any]:
        params = _address_params(owner, location) or None
        try:
            response = client.api["storage-pools"][safe_segment(request.pool)]["volumes"]["custom"].post(
                json={
                    "name": request.name,
                    "type": request.type,
                    "config": request.config,
                    "description": request.description,
                    "content_type": request.content_type,
                },
                params=params,
                timeout=write_timeout(VOLUME_WRITE_WAIT_SECONDS),
            )
        except LXDAPIException as exc:
            if getattr(exc.response, "status_code", None) == 404:
                raise HTTPException(
                    status_code=404, detail=f"Storage pool '{request.pool}' not found in project '{owner}'"
                ) from exc
            raise
        wait_for_lxd_operation(client, response, timeout=VOLUME_WRITE_WAIT_SECONDS, project=owner)
        current_write().succeeded()
        try:
            return (
                _volume_node(client, request.pool, "custom", request.name).get(params=params).json().get("metadata")
                or {}
            )
        except Exception as exc:  # noqa: BLE001 - the volume exists; the answer falls back to the request
            logger.warning("Created volume %s on %s but could not read it back: %s", request.name, host, exc)
            return {}

    try:
        async with serialize_cluster_configuration(db, host, wait_seconds=CONFIGURATION_LOCK_WAIT_SECONDS):
            client, owner = await _volume_write_target(lxd_service, host, project, db)
            volume = await _run_volume_write(_create, client, owner, host=host, label="storage_volume.create")
        # Readers hold a cached list; without this the change is invisible until the TTL.
        _invalidate_volume_lists()
        _announce("orcastra.volume.created.v1", "volume.created", host, owner, request.name)
        return {
            "success": True,
            "message": f"Storage volume {request.name} created successfully",
            "volume": StorageVolumeInfo(
                name=volume.get("name") or request.name,
                type=volume.get("type") or request.type,
                pool=request.pool,
                description=volume.get("description") or "",
                config=volume.get("config") or {},
                used_by=volume.get("used_by") or [],
                content_type=volume.get("content_type") or "",
                node=host,
                project=owner,
                location=volume.get("location") or location,
            )
        }
    except asyncio.CancelledError:
        # The caller left while the cluster was applying it, and the change landed.
        if current_write().landed:
            _announce("orcastra.volume.created.v1", "volume.created", host, current_write().project or DEFAULT_PROJECT, request.name)
        raise
    except HTTPException:
        raise
    except Exception as e:
        if audit_error_code(e) == "LXD_TIMEOUT":
            clear_lists_while_a_write_lands(_invalidate_volume_lists)
        current_write().failed(e)
        raise cluster_call_error(
            logger, e, host=host, action="creating the storage volume", noun="Storage volume", name=request.name
        ) from None


def _config_to_send(
    asked: Optional[Dict[str, str]], current: Optional[Dict[str, str]]
) -> Optional[Dict[str, str]]:
    """The whole config a volume PUT carries.

    LXD refuses a PUT that drops a `volatile.` key it set itself, so those are carried over.
    """
    if asked is None:
        return current
    return {**{key: value for key, value in (current or {}).items() if key.startswith("volatile.")}, **asked}


@router.put(
    "/{volume_type}/{volume_name}",
    response_model=dict,
    summary="Update storage volume",
    description="Update an existing storage volume.",
)
@audited_write("storage.volume.update", "storage_volume", target="volume_name", project="project")
async def update_storage_volume(
    volume_type: VolumeType,
    volume_name: str = Path(
        ..., pattern=LXD_VOLUME_NAME_PATTERN, description=LXD_VOLUME_NAME_DESCRIPTION
    ),
    host: str = Query(..., pattern=LXD_NAME_PATTERN, description="Target cluster"),
    pool: str = Query(..., pattern=LXD_VOLUME_NAME_PATTERN, description="Storage pool name"),
    config: Optional[Dict[str, str]] = Body(None),
    description: Optional[str] = Body(None),
    project: Optional[str] = Query(
        None, pattern=LXD_NAME_PATTERN, description="Project that holds the volume (the row's project)"
    ),
    location: Optional[str] = Query(
        None, pattern=LXD_NAME_PATTERN, description="Cluster member that holds it (the row's location)"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    _rbac: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Update a storage volume."""
    verify_cluster_access(host)
    requested_project = project or DEFAULT_PROJECT
    if not project_is_visible(host, requested_project):
        raise HTTPException(status_code=403, detail="Access denied to this project")
    current_write().details.update(
        pool=pool,
        type=volume_type,
        fields=[name for name, value in (("config", config), ("description", description)) if value is not None],
    )

    def _update(client: Any, owner: str) -> None:
        node = _volume_node(client, pool, volume_type, volume_name)
        params = _address_params(owner, location) or None
        current = node.get(params=params).json().get("metadata") or {}
        body: Dict[str, object] = {}
        kept = _config_to_send(config, current.get("config"))
        if kept is not None:
            body["config"] = kept
        if description is not None:
            body["description"] = description
        elif current.get("description") is not None:
            body["description"] = current.get("description")
        # PUT the whole object; PATCH would merge.
        response = node.put(json=body, params=params, timeout=write_timeout(VOLUME_WRITE_WAIT_SECONDS))
        wait_for_lxd_operation(client, response, timeout=VOLUME_WRITE_WAIT_SECONDS, project=owner)
        current_write().succeeded()

    try:
        async with serialize_cluster_configuration(db, host, wait_seconds=CONFIGURATION_LOCK_WAIT_SECONDS):
            client, owner = await _volume_write_target(lxd_service, host, project, db)
            await _run_volume_write(_update, client, owner, host=host, label="storage_volume.update")
        # Readers hold a cached list; without this the change is invisible until the TTL.
        _invalidate_volume_lists()
        return {
            "success": True,
            "message": f"Storage volume {volume_name} updated successfully"
        }
    except HTTPException:
        raise
    except Exception as e:
        if audit_error_code(e) == "LXD_TIMEOUT":
            clear_lists_while_a_write_lands(_invalidate_volume_lists)
        current_write().failed(e)
        raise cluster_call_error(
            logger, e, host=host, action="updating the storage volume", noun="Storage volume", name=volume_name
        ) from None


# How many attachments the 409 names before it stops listing and starts counting.
_ATTACHMENTS_NAMED_IN_ERROR = 5


def _in_use_detail(volume_name: str, references: List[str]) -> str:
    """Name what is holding a volume, from its raw LXD used_by references.

    The references are API paths, ex; /1.0/instances/web-01?project=acme. They are resolved to
    instance names through the same parser the tenant visibility filter uses.
    """
    names = []
    for reference in references:
        _project, instance = parse_lxd_reference(reference)
        names.append(instance or reference)
    shown = ", ".join(names[:_ATTACHMENTS_NAMED_IN_ERROR])
    rest = len(names) - _ATTACHMENTS_NAMED_IN_ERROR
    if rest > 0:
        shown = f"{shown} and {rest} more"
    return (
        f"Storage volume '{volume_name}' is attached to {len(names)} instance(s): {shown}. "
        "Detach it from each before deleting."
    )


@router.delete(
    "/{volume_type}/{volume_name}",
    response_model=dict,
    summary="Delete storage volume",
    description=(
        "Delete a storage volume. Refuses with 409 when the volume is still attached to an "
        "instance; there is no force, because LXD cannot remove an attached volume."
    ),
    responses={
        200: {"description": "Volume deleted"},
        403: {"description": "Cluster out of scope"},
        404: {"description": "No such volume on that cluster"},
        409: {"description": "Volume still attached to an instance"},
        503: {"description": "Cluster unreachable"},
    },
)
@audited_write("storage.volume.delete", "storage_volume", target="volume_name", project="project")
async def delete_storage_volume(
    volume_type: VolumeType,
    volume_name: str = Path(
        ..., pattern=LXD_VOLUME_NAME_PATTERN, description=LXD_VOLUME_NAME_DESCRIPTION
    ),
    host: str = Query(..., pattern=LXD_NAME_PATTERN, description="Target cluster"),
    pool: str = Query(..., pattern=LXD_VOLUME_NAME_PATTERN, description="Storage pool name"),
    project: Optional[str] = Query(
        None, pattern=LXD_NAME_PATTERN, description="Project that holds the volume (the row's project)"
    ),
    location: Optional[str] = Query(
        None, pattern=LXD_NAME_PATTERN, description="Cluster member that holds it (the row's location)"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    _rbac: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Delete a storage volume."""
    verify_cluster_access(host)
    requested_project = project or DEFAULT_PROJECT
    if not project_is_visible(host, requested_project):
        raise HTTPException(status_code=403, detail="Access denied to this project")
    current_write().details.update(pool=pool, type=volume_type)

    def _delete(client: Any, owner: str) -> None:
        node = _volume_node(client, pool, volume_type, volume_name)
        params = _address_params(owner, location) or None

        # Refuse before asking the daemon, so the 409 names what holds the volume. LXD would
        # reject an attached volume anyway, and unlike an image there is no force: an
        # attached volume cannot be removed.
        current = node.get(params=params).json().get("metadata") or {}
        attached = list(current.get("used_by") or [])
        if attached:
            raise HTTPException(status_code=409, detail=_in_use_detail(volume_name, attached))

        # important: on a clustered host a per-member pool holds one volume of this name per
        # member. Without a target LXD refuses the ambiguity; the caller passes the row's
        # location, and this never guesses a member.
        response = node.delete(params=params, timeout=write_timeout(VOLUME_WRITE_WAIT_SECONDS))
        wait_for_lxd_operation(client, response, timeout=VOLUME_WRITE_WAIT_SECONDS, project=owner)
        current_write().succeeded()

    try:
        async with serialize_cluster_configuration(db, host, wait_seconds=CONFIGURATION_LOCK_WAIT_SECONDS):
            client, owner = await _volume_write_target(lxd_service, host, project, db)
            await _run_volume_write(_delete, client, owner, host=host, label="storage_volume.delete")
        # Readers hold a cached list; without this the change is invisible until the TTL.
        _invalidate_volume_lists()
        _announce("orcastra.volume.deleted.v1", "volume.deleted", host, owner, volume_name)
        return {
            "success": True,
            "message": f"Storage volume {volume_name} deleted successfully"
        }
    except asyncio.CancelledError:
        # The caller left while the cluster was applying it, and the change landed.
        if current_write().landed:
            _announce("orcastra.volume.deleted.v1", "volume.deleted", host, current_write().project or DEFAULT_PROJECT, volume_name)
        raise
    except HTTPException:
        raise
    except Exception as e:
        if audit_error_code(e) == "LXD_TIMEOUT":
            clear_lists_while_a_write_lands(_invalidate_volume_lists)
        current_write().failed(e)
        raise cluster_call_error(
            logger, e, host=host, action="deleting the storage volume", noun="Storage volume", name=volume_name
        ) from None
