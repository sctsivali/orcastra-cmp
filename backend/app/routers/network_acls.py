"""Network ACL endpoints: list, read, create, update and delete LXD network ACLs."""

import requests.exceptions as requests_exc
from fastapi import APIRouter, HTTPException, Depends, Query, Body, Header, Response
from typing import Any, Callable, Dict, List, Optional, Tuple
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from app.services.lxd.acl_rules import rule_list_problem, validate_rules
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
from app.models.schemas import FanoutReachability
from app.services.lxd_service import (
    LXDService,
    get_lxd_service,
    require_client,
)
from app.core.dependencies import check_read_only_mode, require_tenant, require_partner, AuthenticatedUser
from app.core.whole_cluster_access import verify_default_project_write
from app.core.host_detail import acl_for_tier, needs_row_cut
from app.core.task_scope import caller_tier
from app.core.org_scope import (
    org_scope_dependency,
    verify_cluster_access,
    project_is_visible,
)
from app.services.lxd.project_scope import (
    DEFAULT_PROJECT,
    list_across_projects,
    list_in_project,
    project_params,
    resolve_owner,
)
from app.core.tenant_visibility import (
    filter_visible_lxd_references,
    tenant_acl_active,
    tenant_may_see_project,
)
from app.services.write_audit import audited_write, current_write
from pydantic import BaseModel, Field, field_validator
from pylxd.exceptions import LXDAPIException

from app.core.error_sanitizer import GENERIC_SERVER_ERROR, sanitize_error
from app.core.blocking import BlockingPoolFull, BlockingTimeout, run_peer_read, run_peer_write
from app.core import swr
from app.core.cache import clear_lists_while_a_write_lands, get_cache_manager, get_resource_list_generation
from app.core.swr import CONFIG_MAX_STALE_SECONDS, Built
from app.core.lxd_errors import (
    OperationStillRunning,
    log_lxd_failure,
    lxd_http_error,
    lxd_offload_error,
    lxd_transport_error,
    read_timed_out,
)
from app.core.lxd_path import safe_segment
from app.services.lxd.utils import wait_for_lxd_operation, write_timeout
from app.services.lxd.lazy_client import connect_or_get_client
from app.core.database import get_db
from app.services.shared_cluster_audit import (
    CONFIGURATION_LOCK_WAIT_SECONDS,
    ClusterConfigurationBusy,
    serialize_cluster_configuration,
)
from app.services.migration_fence import (
    MigrationFenceConflict,
    assert_project_not_migration_fenced,
)
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/network-acls",
    tags=["Network ACLs"],
    dependencies=[Depends(require_tenant()), Depends(org_scope_dependency)],
)

# Pool for the per-cluster listing fan-out.
_list_executor = ThreadPoolExecutor(max_workers=10, thread_name_prefix="acl_list")
# An ACL write on LXD 6.9 is an operation; see NETWORK_WRITE_WAIT_SECONDS in networks.py.
ACL_WRITE_WAIT_SECONDS = 60
# A connect, a read and one write that waits up to ACL_WRITE_WAIT_SECONDS for its operation.
ACL_WRITE_WALL_SECONDS = 150.0


class NetworkACLInfo(BaseModel):
    """One network ACL and the project that holds it."""
    name: str = Field(..., description="ACL name")
    description: str = Field("", description="ACL description")
    ingress: List[Dict[str, Any]] = Field(default_factory=list, description="Ingress rules")
    egress: List[Dict[str, Any]] = Field(default_factory=list, description="Egress rules")
    config: Dict[str, str] = Field(default_factory=dict, description="ACL configuration")
    used_by: List[str] = Field(default_factory=list, description="Resources using this ACL")
    node: str = Field("", description="Cluster where the network ACL is defined")
    project: str = Field(
        DEFAULT_PROJECT,
        description="LXD project that holds this ACL",
    )


class NetworkACLDetail(NetworkACLInfo):
    """A single ACL as read from the daemon, with the version it was read at."""
    etag: Optional[str] = Field(
        None,
        description=(
            "Opaque version of the ACL as LXD holds it. Send it back as the If-Match header "
            "on PUT and a write over someone else's change is refused with 412."
        ),
    )


# LXD's own rule for an ACL name. Checked here so a bad name is a 422 at the boundary, not
# the daemon's refusal surfacing as a 500.
_ACL_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9-]*$")

STALE_ACL_DETAIL = (
    "This ACL changed since it was read. Reload it and apply the change again."
)


def _http_status_for(exc: Exception) -> int:
    """The daemon's own 4xx is the caller's mistake and keeps its status; anything else is ours."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return status if status in (400, 404, 409, 412) else 500


def _detail_for(exc: Exception) -> str:
    """LXD's 412 text names two hashes, so it is replaced with a plain sentence.

    Anything else is the daemon's own text, so it goes through the sanitiser the way every
    other router's error does: a 4xx keeps its status but never carries a host or a path.
    """
    return STALE_ACL_DETAIL if _http_status_for(exc) == 412 else sanitize_error(str(exc))


def _acl_failure(exc: Exception, host: str, action: str, what: str) -> HTTPException:
    """Log a failed ACL call once, at the level its cause deserves, and map it to its status.

    A transport failure is answered before the daemon-status rule: a call that never reached
    the daemon, or timed out waiting for it, carries no LXD status, and as a 500 main.py would
    replace it with an opaque reference. The 503/504 from lxd_transport_error tells the operator
    whether the host is down or slow (it logs the 503 itself). A failure that is neither the
    daemon's answer nor the transport is this service's own, and its text stays in the log.
    """
    if isinstance(exc, (BlockingTimeout, BlockingPoolFull, ClusterConfigurationBusy)):
        log_lxd_failure(logger, what, exc)
        return lxd_offload_error(exc, host, action)
    if isinstance(exc, (requests_exc.ConnectionError, requests_exc.Timeout)):
        if read_timed_out(exc):
            log_lxd_failure(logger, what, exc)
        return lxd_transport_error(exc, host, action)
    log_lxd_failure(logger, what, exc)
    if not isinstance(exc, LXDAPIException):
        return HTTPException(status_code=500, detail=GENERIC_SERVER_ERROR)
    if isinstance(exc, OperationStillRunning):
        return lxd_http_error(exc, "Network ACL", what)
    return HTTPException(status_code=_http_status_for(exc), detail=_detail_for(exc))


def _connected_owner(lxd_service: LXDService, host: str, project: Optional[str]) -> Tuple[Any, str]:
    """The cluster's client and the project that holds `project`'s ACLs. Blocking."""
    client = require_client(connect_or_get_client(lxd_service, host), host)
    return client, resolve_owner(client, "network-acls", project)


async def _run_acl_write(function: Callable[..., Any], *args: Any, host: str, label: str) -> Any:
    """One bounded ACL write off the event loop, under the caller's cluster-configuration lock."""
    return await run_peer_write(
        function, *args, peer=host, lane="network_acl", label=f"{label}[{host}]", timeout=ACL_WRITE_WALL_SECONDS
    )


def _invalidate_acl_lists() -> None:
    get_cache_manager().invalidate_resource_cache("network_acls")


async def _run_acl_change(function: Callable[..., Any], *args: Any, host: str, label: str) -> Any:
    """`_run_acl_write` for a call that changes an ACL: the cached lists are cleared however it ends.

    A failure may have been applied (a lost connection, a timeout), and an operation LXD is still
    running will be, so the lists are cleared again while it lands.
    """
    try:
        return await _run_acl_write(function, *args, host=host, label=label)
    except (OperationStillRunning, BlockingTimeout, requests_exc.Timeout):
        clear_lists_while_a_write_lands(_invalidate_acl_lists)
        raise
    finally:
        get_cache_manager().invalidate_resource_cache("network_acls")


async def _acl_write_target(
    lxd_service: LXDService, host: str, project: Optional[str], db: AsyncSession, user: AuthenticatedUser
) -> Tuple[Any, str]:
    """The client and owning project of an ACL write, once this caller may change ACLs there.

    Call it under the cluster-configuration lock: the write that follows relies on this answer.
    """
    client, owner = await _run_acl_write(
        _connected_owner, lxd_service, host, project, host=host, label="network_acl.scope"
    )
    if not project_is_visible(host, owner):
        raise HTTPException(status_code=403, detail="Access denied to this network ACL")
    current_write().project = owner
    await verify_default_project_write(host, owner, db, user)
    for fenced_project in sorted({project or DEFAULT_PROJECT, owner}):
        try:
            await assert_project_not_migration_fenced(cluster_id=host, project=fenced_project, db=db)
        except MigrationFenceConflict as exc:
            raise HTTPException(status_code=409, detail=exc.detail) from exc
    return client, owner


def _require_accepted(response: Any, verb: str, accepted: Tuple[int, ...]) -> None:
    if response.status_code not in accepted:
        raise HTTPException(status_code=500, detail=f"Could not {verb} network ACL")


def _is_missing(exc: Exception) -> bool:
    return isinstance(exc, LXDAPIException) and _http_status_for(exc) == 404


def _etag_of(response: Any) -> Optional[str]:
    """The ETag header of a raw pylxd read, or None when the daemon (or a fake) sent none."""
    headers = getattr(response, "headers", None)
    return headers.get("ETag") if headers else None


def _etags_match(sent: str, current: Optional[str]) -> bool:
    """LXD trims the quotes before comparing, so a client that strips them is not refused."""
    return current is None or sent.strip().strip('"') == current.strip().strip('"')


class NetworkACLCreateRequest(BaseModel):
    """Request body for creating a network ACL."""
    name: str = Field(..., min_length=1, max_length=63, description="ACL name")
    description: str = Field("", description="ACL description")
    ingress: List[Dict[str, Any]] = Field(default_factory=list, description="Ingress rules")
    egress: List[Dict[str, Any]] = Field(default_factory=list, description="Egress rules")
    config: Dict[str, str] = Field(default_factory=dict, description="ACL configuration")

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        if not _ACL_NAME_RE.fullmatch(v):
            raise ValueError(
                "Name must start with a letter and contain only letters, numbers and hyphens"
            )
        return v

    @field_validator("ingress", "egress")
    @classmethod
    def _validate_rule_ports(cls, v: List[Dict[str, Any]], info: Any) -> List[Dict[str, Any]]:
        problem = rule_list_problem(v, info.field_name)
        if problem:
            raise ValueError(problem)
        return v


class NetworkACLListResponse(FanoutReachability):
    """Network ACLs across the requested clusters."""
    total: int = Field(..., description="Total number of ACLs")
    acls: List[NetworkACLInfo] = Field(..., description="List of network ACLs")
    nodes: List[str] = Field(..., description="Clusters included in this response")


def _fetch_acls_for_node(
    lxd_service: LXDService, node_name: str, project: Optional[str] = None
) -> NodeRead[NetworkACLInfo]:
    """Network ACLs on one cluster. Runs in the thread pool.

    LXD scopes network ACLs by project and gives them no feature key of their own, so they
    follow features.networks: a project holding its own networks holds its own ACLs too. A
    read that could not cover every project is a partial read; a listing that failed
    propagates and the caller names the cluster.
    """
    client = lxd_service.connection_manager.get_client(node_name)
    if client is None:
        # important: unreachable is not empty. Raise the connection error so the
        # node is named as unreachable; reading from None would otherwise fail with
        # an AttributeError and be reported as a failed read.
        raise LXDConnectionError(f"Could not connect to {node_name}")
    read: NodeRead[NetworkACLInfo] = NodeRead()
    if project:
        owner = resolve_owner(client, "network-acls", project)
        rows = list_in_project(client, "network-acls", owner)
    else:
        rows, complete = list_across_projects(client, "network-acls")
        if not complete:
            read.lost("not every project could be read")
    for acl_data in rows:
        try:
            read.rows.append(NetworkACLInfo(
                name=acl_data.get('name', ''),
                description=acl_data.get('description', ''),
                ingress=acl_data.get('ingress') or [],
                egress=acl_data.get('egress') or [],
                config=acl_data.get('config') or {},
                used_by=acl_data.get('used_by') or [],
                node=node_name,
                project=acl_data.get('project') or DEFAULT_PROJECT,
            ))
        except Exception as exc:  # noqa: BLE001 - one malformed row is named, not fatal
            read.lost(f"ACL {acl_data.get('name', '?')}: {type(exc).__name__}")
    return read


@router.get(
    "",
    response_model=NetworkACLListResponse,
    summary="List all network ACLs",
    description="Get a list of all network ACLs from connected clusters.",
)
async def list_network_acls(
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
    """List the network ACLs the caller may see."""
    if host:
        verify_cluster_access(host)
    cache = get_cache_manager()

    async def build() -> Built:
        nodes_to_query = [host] if host else lxd_service.connection_manager.get_node_names()

        # All clusters in parallel, CLUSTER_WALL_SECONDS each (see fanout.gather_clusters).
        results = await gather_clusters(
            nodes_to_query,
            lambda node_name: _fetch_acls_for_node(lxd_service, node_name, project),
            executor=_list_executor,
            label="network_acls.list",
            memo_key=f"network_acls:host={host}:project={project or '*'}",
            generation=lambda: get_resource_list_generation(cache, "network_acls"),
        )

        # important: two things make a node absent, and both must be named. A node can fail
        # during the fan-out, or never be asked at all: connection_manager.get_node_names()
        # returns only nodes with a live client, while the fleet is whatever Vault has
        # registered. Naming only the first kind leaves a dead cluster silently missing.
        seeded: List[str] = (
            [] if host else sorted(set(lxd_service.get_node_names()) - set(nodes_to_query))
        )
        fan = collect(
            nodes_to_query, results, noun="network ACLs", reasons_visible=not tenant_acl_active()
        )
        unreachable_nodes: List[str] = list(seeded)
        unreachable_nodes.extend(fan.unreachable_nodes)
        # important: neither a partial answer nor a cluster this worker never tried is cached
        # (fanout.unattempted); a cluster known to be down is, for a shorter time.
        cacheable = fan.cacheable_despite_outages and not unattempted(
            seeded, lxd_service.connection_manager
        )
        ttl = LATE_FRESH_SECONDS if fan.late_nodes else (DEGRADED_CACHE_TTL if unreachable_nodes else 180)
        all_acls = fan.rows

        # important: a Partner is scoped by cluster, not by project, and the used_by filter
        # below never runs for them. An ACL body is a firewall policy, so on a shared cluster
        # this is the only thing keeping one organization's rules out of another's console.
        all_acls = [a for a in all_acls if project_is_visible(a.node, a.project)]
        # used_by is held to the caller's bound for every role; only a tenant loses the row
        # when nothing they may see uses it.
        for acl in all_acls:
            acl.used_by = filter_visible_lxd_references(acl.node, acl.used_by)

        if tenant_acl_active():
            visible_acls = []
            for acl in all_acls:
                # Ownership as well as usage: see tenant_may_see_project.
                if not tenant_may_see_project(acl.node, acl.project):
                    continue
                if acl.used_by:
                    visible_acls.append(acl)
            all_acls = visible_acls

        response = NetworkACLListResponse(
            total=len(all_acls),
            acls=all_acls,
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
            logger.warning("Not caching network ACLs: %s", fan.node_errors or "nothing answered, or a cluster is untried")
        return Built(
            value=response,
            body=response.model_dump(),
            fresh_for=ttl if cacheable else None,
            max_stale=None if fan.late_nodes else CONFIG_MAX_STALE_SECONDS,
        )

    try:
        # e1 is the cache body version; bump it when the body changes shape. The project belongs in
        # the key: get_scope_cache_key mixes in the caller's scope but not the query.
        served = await swr.serve(
            cache=cache,
            base_key=f"network_acls:list:e1:host={host}:project={project or '*'}",
            fresh=fresh,
            build=build,
            generation=lambda: get_resource_list_generation(cache, "network_acls"),
            label="network ACLs",
        )
        listed = served.as_model(NetworkACLListResponse)
        tier = caller_tier()
        if needs_row_cut(tier):
            # Trimmed on the way out, after the cache, so the body cached per scope stays whole.
            listed = listed.model_copy(update={"acls": [acl_for_tier(acl, tier) for acl in listed.acls]})
        return listed
    except HTTPException:
        # An authorization refusal stays a 403. The generic handler below would wrap it into
        # a 500 reading "403: Access denied ...", which misleads clients and pages on-call.
        raise
    except Exception as e:
        # Each node's own failure is already a named row above, so this is a fault in the handler.
        logger.error(f"Network ACL list failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=GENERIC_SERVER_ERROR) from None


@router.get(
    "/{acl_name}",
    response_model=NetworkACLDetail,
    summary="Get network ACL details",
    description=(
        "Get detailed information about a specific network ACL, with the ETag to send back "
        "as If-Match on an update."
    ),
)
async def get_network_acl(
    acl_name: str,
    http_response: Response,
    host: str = Query(..., description="Target cluster"),
    project: Optional[str] = Query(
        None, description="LXD project holding the ACL (default project when omitted)"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
):
    """Get details for a specific network ACL."""
    verify_cluster_access(host)

    def _read() -> Tuple[str, Dict[str, Any], Optional[str]]:
        client, owner = _connected_owner(lxd_service, host, project)
        if not project_is_visible(host, owner):
            raise HTTPException(status_code=403, detail="Access denied to this network ACL")
        response = client.api["network-acls"][safe_segment(acl_name)].get(params=project_params(owner))
        if response.status_code != 200:
            raise HTTPException(status_code=404, detail=f"Network ACL {acl_name} not found")
        return owner, response.json().get("metadata") or {}, _etag_of(response)

    try:
        owner, acl_data, etag = await run_peer_read(_read, peer=host, label=f"network_acl.read[{host}]")
        used_by = filter_visible_lxd_references(host, acl_data.get('used_by') or [])
        if tenant_acl_active() and not used_by:
            raise HTTPException(status_code=403, detail="Access denied to this network ACL")
        if etag:
            http_response.headers["ETag"] = etag
        detail = NetworkACLDetail(
            name=acl_data.get('name', ''),
            description=acl_data.get('description', ''),
            ingress=acl_data.get('ingress') or [],
            egress=acl_data.get('egress') or [],
            config=acl_data.get('config') or {},
            used_by=used_by,
            node=host,
            project=acl_data.get('project') or owner,
            etag=etag,
        )
        return acl_for_tier(detail, caller_tier())
    except HTTPException:
        raise
    except Exception as e:
        # A missing ACL is an answer (a second tab deleted it, a teardown came first), not an
        # incident; an unreachable cluster is not a missing ACL.
        if _is_missing(e):
            raise HTTPException(status_code=404, detail=f"Network ACL {acl_name} not found") from None
        raise _acl_failure(
            e, host, f"reading network ACL '{acl_name}'", f"Network ACL read of {acl_name} on {host}"
        ) from None


@router.post(
    "",
    response_model=dict,
    summary="Create network ACL",
    description="Create a new network ACL.",
)
@audited_write("network.acl.create", "network_acl", target="request.name", project="project")
async def create_network_acl(
    request: NetworkACLCreateRequest,
    host: str = Query(..., description="Target cluster"),
    project: Optional[str] = Query(
        None, description="LXD project holding the ACL (default project when omitted)"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    _rbac: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Create a new network ACL."""
    verify_cluster_access(host)
    requested_project = project or DEFAULT_PROJECT
    if not project_is_visible(host, requested_project):
        raise HTTPException(status_code=403, detail="Access denied to this network ACL")
    current_write().details.update(
        description=request.description,
        ingress_rules=len(request.ingress),
        egress_rules=len(request.egress),
    )

    def _create(client: Any, owner: str) -> None:
        response = client.api["network-acls"].post(
            json={
                "name": request.name,
                "description": request.description,
                "ingress": request.ingress,
                "egress": request.egress,
                "config": request.config,
            },
            params=project_params(owner),
            timeout=write_timeout(ACL_WRITE_WAIT_SECONDS),
        )
        # LXD 6.9 answers with an operation (storage_and_network_operations); settle it before
        # reporting success, or the list right after the create does not hold the ACL yet.
        wait_for_lxd_operation(client, response, timeout=ACL_WRITE_WAIT_SECONDS)
        _require_accepted(response, "create", (200, 201, 202))
        current_write().succeeded()

    try:
        async with serialize_cluster_configuration(db, host, wait_seconds=CONFIGURATION_LOCK_WAIT_SECONDS):
            client, owner = await _acl_write_target(lxd_service, host, project, db, _rbac)
            await _run_acl_change(_create, client, owner, host=host, label="network_acl.create")
        return {
            "success": True,
            "message": f"Network ACL {request.name} created successfully"
        }
    except HTTPException:
        raise
    except Exception as e:
        current_write().failed(e)
        raise _acl_failure(
            e, host, f"creating network ACL '{request.name}'", f"Network ACL create of {request.name} on {host}"
        ) from None


@router.put(
    "/{acl_name}",
    response_model=dict,
    summary="Update network ACL",
    description="Update an existing network ACL.",
)
@audited_write("network.acl.update", "network_acl", target="acl_name", project="project")
async def update_network_acl(
    acl_name: str,
    host: str = Query(..., description="Target cluster"),
    description: Optional[str] = Body(None),
    ingress: Optional[List[Dict[str, Any]]] = Body(None),
    egress: Optional[List[Dict[str, Any]]] = Body(None),
    config: Optional[Dict[str, str]] = Body(None),
    project: Optional[str] = Query(
        None, description="LXD project holding the ACL (default project when omitted)"
    ),
    if_match: Optional[str] = Header(
        None,
        description=(
            "The etag from the single read. When sent, the write is refused with 412 if the "
            "ACL changed since; when omitted the write is unconditional."
        ),
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    _rbac: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Update a network ACL."""
    verify_cluster_access(host)
    validate_rules(ingress, "ingress")
    validate_rules(egress, "egress")
    requested_project = project or DEFAULT_PROJECT
    if not project_is_visible(host, requested_project):
        raise HTTPException(status_code=403, detail="Access denied to this network ACL")
    changes = {
        name: value
        for name, value in (("description", description), ("ingress", ingress), ("egress", egress), ("config", config))
        if value is not None
    }
    current_write().details.update(fields=sorted(changes), etag_checked=bool(if_match))

    def _update(client: Any, owner: str) -> None:
        scope = project_params(owner)
        node = client.api["network-acls"][safe_segment(acl_name)]
        current = node.get(params=scope)
        if current.status_code != 200:
            raise HTTPException(status_code=404, detail=f"Network ACL {acl_name} not found")
        # important: compared here as well as by the daemon. The read-modify-write below is
        # built on this read, so a precondition the read already contradicts must not be
        # turned into a PUT at all, and a daemon that ignored If-Match would still be caught.
        if if_match and not _etags_match(if_match, _etag_of(current)):
            raise HTTPException(status_code=412, detail=STALE_ACL_DETAIL)
        put_kwargs: Dict[str, Any] = {
            "json": {**(current.json().get("metadata") or {}), **changes},
            "params": scope,
            "timeout": write_timeout(ACL_WRITE_WAIT_SECONDS),
        }
        if if_match:
            put_kwargs["headers"] = {"If-Match": if_match}
        response = node.put(**put_kwargs)
        wait_for_lxd_operation(client, response, timeout=ACL_WRITE_WAIT_SECONDS)
        _require_accepted(response, "update", (200, 202))
        current_write().succeeded()

    try:
        async with serialize_cluster_configuration(db, host, wait_seconds=CONFIGURATION_LOCK_WAIT_SECONDS):
            client, owner = await _acl_write_target(lxd_service, host, project, db, _rbac)
            await _run_acl_change(_update, client, owner, host=host, label="network_acl.update")
        return {
            "success": True,
            "message": f"Network ACL {acl_name} updated successfully"
        }
    except HTTPException:
        raise
    except Exception as e:
        current_write().failed(e)
        raise _acl_failure(
            e, host, f"updating network ACL '{acl_name}'", f"Network ACL update of {acl_name} on {host}"
        ) from None


@router.delete(
    "/{acl_name}",
    response_model=dict,
    summary="Delete network ACL",
    description="Delete a network ACL.",
)
@audited_write("network.acl.delete", "network_acl", target="acl_name", project="project")
async def delete_network_acl(
    acl_name: str,
    host: str = Query(..., description="Target cluster"),
    project: Optional[str] = Query(
        None, description="LXD project holding the ACL (default project when omitted)"
    ),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    _rbac: AuthenticatedUser = Depends(require_partner()),
    db: AsyncSession = Depends(get_db),
):
    """Delete a network ACL."""
    verify_cluster_access(host)
    requested_project = project or DEFAULT_PROJECT
    if not project_is_visible(host, requested_project):
        raise HTTPException(status_code=403, detail="Access denied to this network ACL")

    def _delete(client: Any, owner: str) -> None:
        response = client.api["network-acls"][safe_segment(acl_name)].delete(
            params=project_params(owner), timeout=write_timeout(ACL_WRITE_WAIT_SECONDS)
        )
        wait_for_lxd_operation(client, response, timeout=ACL_WRITE_WAIT_SECONDS)
        _require_accepted(response, "delete", (200, 202))
        current_write().succeeded()

    try:
        async with serialize_cluster_configuration(db, host, wait_seconds=CONFIGURATION_LOCK_WAIT_SECONDS):
            client, owner = await _acl_write_target(lxd_service, host, project, db, _rbac)
            await _run_acl_change(_delete, client, owner, host=host, label="network_acl.delete")
        return {
            "success": True,
            "message": f"Network ACL {acl_name} deleted successfully"
        }
    except HTTPException:
        raise
    except Exception as e:
        current_write().failed(e)
        raise _acl_failure(
            e, host, f"deleting network ACL '{acl_name}'", f"Network ACL delete of {acl_name} on {host}"
        ) from None
