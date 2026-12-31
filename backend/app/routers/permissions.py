"""
API Router for Identity and Group management (Permissions).
Provides endpoints for managing LXD identities and groups.
"""

from fastapi import APIRouter, HTTPException, Depends, Query, Body
from typing import Any, Callable, Dict, List, Literal, Optional, Set
import logging
import asyncio
from concurrent.futures import ThreadPoolExecutor

from pylxd.exceptions import LXDAPIException
from app.services.lxd.exceptions import LXDConnectionError
from app.services.lxd.fanout import NodeRead, collect, complete_reasons
from app.models.schemas import FanoutReachability
from app.services.lxd_service import (
    LXDService,
    get_lxd_service,
    require_client,
)
from app.core.database import get_db
from app.core.dependencies import AuthenticatedUser, check_read_only_mode, get_current_user, require_partner
from app.core.org_scope import org_scope_dependency, verify_cluster_access
from app.core.whole_cluster_access import clusters_held_elsewhere, verify_whole_cluster_access
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.cache import get_cache_manager
from app.core.blocking import run_peer_read, run_peer_write
from app.core.error_sanitizer import sanitize_error
from app.core.lxd_errors import cluster_call_error, log_lxd_failure
from app.services.lxd.group_permissions import GroupPartlyApplied, replace_permissions, set_description
from app.services.lxd.lazy_client import connect_or_get_client
from app.services.shared_cluster_audit import serialize_cluster_family
from app.services.write_audit import audited_write, current_write
from pydantic import BaseModel, Field
from app.core.lxd_path import safe_segment
from app.services.lxd import client_identities

logger = logging.getLogger(__name__)

identities_router = APIRouter(
    prefix="/identities",
    tags=["Identities"],
    dependencies=[Depends(require_partner()), Depends(org_scope_dependency)],
)

groups_router = APIRouter(
    prefix="/groups",
    tags=["Groups"],
    dependencies=[Depends(require_partner()), Depends(org_scope_dependency)],
)

_executor = ThreadPoolExecutor(max_workers=5)

DAEMON_TIMEOUT = (5, 30)
# How long a write queues behind the ones ahead of it on the same cluster.
PERMISSION_TURN_SECONDS = 60.0
# A connect, a read and one write.
PERMISSION_WRITE_WALL_SECONDS = 90.0
# Each permission is a pause, a PUT and a verifying read (services/lxd/group_permissions.py).
SECONDS_PER_PERMISSION = 3.0
# Each one holds the cluster's permission queue for about a second.
MAX_GROUP_PERMISSIONS = 500


class IdentityInfo(BaseModel):
    """An LXD identity, or on Incus a trust-store certificate."""
    id: str = Field(..., description="Identity ID")
    name: str = Field("", description="Identity name")
    type: str = Field("", description="Identity type (display name)")
    auth_type: str = Field("", description="Authentication type for API (tls or oidc)")
    groups: List[str] = Field(default_factory=list, description="Groups this identity belongs to")
    node: str = Field("", description="Cluster this identity belongs to")
    # Incus has no identities or groups: its clients are trust-store certificates, each restricted
    # to a list of projects or not. On an Incus row `id` is the fingerprint and `groups` is empty.
    engine: str = Field("lxd", description="lxd (an identity) or incus (a trust-store certificate)")
    restricted: Optional[bool] = Field(None, description="Incus only: whether the certificate is held to `projects`")
    projects: Optional[List[str]] = Field(None, description="Incus only: the projects a restricted certificate reaches")


class GroupIdentities(BaseModel):
    """Group identities organized by auth type."""
    tls: List[str] = Field(default_factory=list, description="TLS certificate identities")
    oidc: List[str] = Field(default_factory=list, description="OIDC identities")


class GroupInfo(BaseModel):
    """An LXD authorization group and its permissions."""
    name: str = Field(..., description="Group name")
    description: str = Field("", description="Group description")
    identities: GroupIdentities = Field(default_factory=GroupIdentities, description="Identities in this group organized by auth type")
    permissions: List[Dict[str, Any]] = Field(default_factory=list, description="Group permissions")
    node: str = Field("", description="Cluster this group belongs to")


class IdentityListResponse(FanoutReachability):
    """Response for listing identities."""
    total: int = Field(..., description="Total number of identities")
    identities: List[IdentityInfo] = Field(..., description="List of identities")
    nodes: List[str] = Field(..., description="Clusters included in this response")
    node_engines: Dict[str, str] = Field(default_factory=dict, description="Engine per answering cluster: lxd or incus")


class GroupListResponse(FanoutReachability):
    """Response for listing groups."""
    total: int = Field(..., description="Total number of groups")
    groups: List[GroupInfo] = Field(..., description="List of groups")
    nodes: List[str] = Field(..., description="Clusters included in this response")
    unsupported_nodes: List[str] = Field(
        default_factory=list, description="Clusters not asked because their engine (Incus) has no groups"
    )


class IdentityAddRequest(BaseModel):
    """Request to add identity to group."""
    auth_type: str = Field(..., description="Authentication type: tls or oidc")
    identity_id: str = Field(..., description="Identity ID or name to add")


def _get_auth_type_from_type(identity_type: str) -> str:
    """Map identity type display name to API auth type."""
    type_lower = identity_type.lower()
    if "oidc" in type_lower:
        return "oidc"
    # Default to tls for certificate-based types
    return "tls"


def _identity_record(client: Any, identity_id: str, auth_type: Optional[str]) -> Dict[str, Any]:
    """One LXD identity. The daemon files it under its auth method, tried in turn when not named."""
    for method in (auth_type,) if auth_type else ("tls", "oidc"):
        try:
            identities = client.api["auth"]["identities"][safe_segment(method)]
            response = identities[safe_segment(identity_id)].get(timeout=DAEMON_TIMEOUT)
        except LXDAPIException as refusal:
            if getattr(refusal.response, "status_code", None) != 404:
                raise
            continue
        return response.json().get("metadata") or {}
    raise HTTPException(status_code=404, detail=f"Identity {identity_id} not found")


def _known_incus(client: Any) -> bool:
    """True only when the cluster has said it is Incus; an unknown engine keeps the LXD path."""
    try:
        return client_identities.engine_of(client) == client_identities.INCUS
    except client_identities.EngineUnknown:
        return False


def _pooled_is_incus(lxd_service: LXDService, node: str) -> bool:
    """Whether the node is Incus, from what its pooled client already says, without a round trip."""
    peek = getattr(lxd_service.connection_manager, "peek_client", None)
    return _known_incus(peek(node)) if callable(peek) else False


def _forget_permission_lists() -> None:
    """A group lists its identities and an identity its groups, so both lists are cleared."""
    cache = get_cache_manager()
    cache.delete_pattern("api_responses", "groups:*")
    cache.delete_pattern("api_responses", "identities:*")


def _permission_error(exc: Exception, host: str, action: str, noun: str, name: str) -> HTTPException:
    """The status of a failed call. LXD's own 4xx keeps its status and its text: it names what is
    wrong with the request (a permission in a project the group cannot view, a duplicate name)."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(exc, LXDAPIException) and status:
        log_lxd_failure(logger, f"{action} {name} on {host}", exc)
        if status == 404:
            return HTTPException(status_code=404, detail=f"{noun} {name} not found")
        return HTTPException(status_code=status if 400 <= status < 500 else 502, detail=sanitize_error(str(exc)))
    return cluster_call_error(logger, exc, host=host, action=action, noun=noun, name=name)


async def _write_permissions(
    write: Callable[[Any], Dict[str, Any]],
    *,
    lxd_service: LXDService,
    host: str,
    db: AsyncSession,
    user: AuthenticatedUser,
    action: str,
    noun: str,
    name: str,
    wall_seconds: float = PERMISSION_WRITE_WALL_SECONDS,
    groups_only: bool = True,
) -> Dict[str, Any]:
    """Run one group or identity write in a worker, alone on its cluster, and answer what it returns.

    `write` receives the client. The whole change is one worker call, so a caller that leaves
    cannot stop it half way.
    """

    def _work() -> Dict[str, Any]:
        client = require_client(connect_or_get_client(lxd_service, host), host)
        if groups_only:
            _refuse_groups_on_incus(client, host)
        answer = write(client)
        current_write().succeeded()
        return answer

    try:
        async with serialize_cluster_family(db, host, "permissions", wait_seconds=PERMISSION_TURN_SECONDS):
            # important: asked again after the wait. Another party can have been given the cluster
            # while this write was queued.
            await verify_whole_cluster_access(host, db, user)
            answer = await run_peer_write(
                _work,
                peer=host,
                lane="permission",
                label=f"{action}[{host}]",
                timeout=wall_seconds,
                after_cancel=_forget_permission_lists,
            )
        _forget_permission_lists()
        return answer
    except HTTPException:
        raise
    except Exception as e:
        # A write that broke off may have changed the group.
        _forget_permission_lists()
        partly = isinstance(e, GroupPartlyApplied) and isinstance(e.__cause__, Exception)
        cause = e.__cause__ if partly else e
        current_write().failed(cause)
        error = _permission_error(cause, host, action, noun, name)
        if partly:
            current_write().details.update(partly_applied=True)
            error.detail = f"{error.detail}. The group may have lost permissions; reload it and save again"
        raise error from None


def _refuse_groups_on_incus(client: Any, host: str) -> None:
    if _known_incus(client):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "groups_not_on_incus",
                "message": f"{host} runs Incus, which has no groups. Its clients are trust-store certificates, "
                "each restricted to its projects; see Identities.",
            },
        )


def _certificate_row(entry: Dict[str, Any], node_name: str) -> IdentityInfo:
    return IdentityInfo(
        id=entry.get("fingerprint") or "",
        name=entry.get("name") or "",
        type=entry.get("type") or "",
        auth_type="tls",
        groups=[],
        node=node_name,
        engine=client_identities.INCUS,
        restricted=bool(entry.get("restricted")),
        projects=list(entry.get("projects") or []),
    )


def _fetch_identities_for_node(lxd_service: LXDService, node_name: str) -> NodeRead[IdentityInfo]:
    """One cluster's identities. Runs in the thread pool.

    A refusal or a failed read propagates to the caller, which names the cluster, so a cluster
    whose identities could not be read never looks like a cluster with none.
    """
    client = lxd_service.connection_manager.get_client(node_name)
    if client is None:
        # important: unreachable is not empty. Raise so the caller names the cluster; a None
        # client would fail below with an AttributeError instead.
        raise LXDConnectionError(f"Could not connect to {node_name}")
    read: NodeRead[IdentityInfo] = NodeRead()
    if _known_incus(client):
        entries = client.api.certificates.get(params={'recursion': '1'}, timeout=(5, 30)).json().get('metadata') or []
        for entry in entries:
            if isinstance(entry, dict):
                read.rows.append(_certificate_row(entry, node_name))
        return read
    # Use recursion=1 to get full details in one call
    response = client.api.auth.identities.get(params={'recursion': '1'}, timeout=(5, 30))
    for identity_data in response.json().get('metadata') or []:
        if not isinstance(identity_data, dict):
            continue
        try:
            identity_type = identity_data.get('type') or ''
            read.rows.append(IdentityInfo(
                id=identity_data.get('id') or '',
                name=identity_data.get('name') or '',
                type=identity_type,
                auth_type=_get_auth_type_from_type(identity_type),
                groups=identity_data.get('groups') or [],
                node=node_name,
                engine=client_identities.LXD,
                restricted=None,
                projects=None,
            ))
        except Exception as exc:  # noqa: BLE001 - one malformed row is named, not fatal
            read.lost(f"identity {identity_data.get('id', '?')}: {type(exc).__name__}")
    return read


# Identity Endpoints
@identities_router.get(
    "",
    response_model=IdentityListResponse,
    summary="List all identities",
    description="Get a list of all identities from connected clusters.",
)
async def list_identities(
    host: Optional[str] = Query(None, description="Filter by a specific cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """List all identities."""
    if host:
        verify_cluster_access(host)
        await verify_whole_cluster_access(host, db, user)
    try:
        # important: another party's groups and identities carry its project URLs and client
        # certificates, so a bounded caller reads them no more than it may change them.
        held = set() if host else await clusters_held_elsewhere(
            [*lxd_service.connection_manager.get_node_names(), *lxd_service.get_node_names()], db, user
        )
        nodes_to_query = [host] if host else [
            node for node in lxd_service.connection_manager.get_node_names() if node not in held
        ]
        
        # Fetch identities from all nodes in parallel
        loop = asyncio.get_event_loop()
        tasks = [
            loop.run_in_executor(_executor, _fetch_identities_for_node, lxd_service, node_name)
            for node_name in nodes_to_query
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        # important: two things make a node absent, and both must be named. A node can fail
        # during the fan-out, or never be asked at all, because
        # connection_manager.get_node_names() returns only nodes with a live client while the
        # fleet is whatever Vault has registered. Naming only the first hides a dead cluster.
        unreachable_nodes: List[str] = (
            [] if host else [
                node for node in sorted(set(lxd_service.get_node_names()) - set(nodes_to_query))
                if node not in held
            ]
        )
        fan = collect(nodes_to_query, results, noun="identities")
        unreachable_nodes.extend(fan.unreachable_nodes)
        all_identities = fan.rows
        node_engines = {
            node: (client_identities.INCUS if _pooled_is_incus(lxd_service, node) else client_identities.LXD)
            for node in nodes_to_query
            if node not in unreachable_nodes
        }
        
        return IdentityListResponse(
            total=len(all_identities),
            identities=all_identities,
            node_engines=node_engines,
            nodes=[node for node in lxd_service.connection_manager.get_node_names() if node not in held],
            unreachable_nodes=unreachable_nodes,
            partial_nodes=fan.partial_nodes,
            node_errors=complete_reasons(unreachable_nodes, fan.node_errors, partial=fan.partial_nodes),
        )
    except HTTPException:
        # A refusal or a 503 keeps its own status instead of becoming a 500.
        raise
    except Exception as e:
        logger.error(f"Error listing identities: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@identities_router.get(
    "/{identity_id}",
    response_model=IdentityInfo,
    summary="Get identity details",
    description="Get detailed information about a specific identity.",
)
async def get_identity(
    identity_id: str,
    host: str = Query(..., description="Target cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
    auth_type: Optional[Literal["tls", "oidc"]] = Query(None, description="Authentication method; both are tried when omitted"),
):
    """Get details for a specific identity."""
    verify_cluster_access(host)
    await verify_whole_cluster_access(host, db, user)

    def _read() -> IdentityInfo:
        client = require_client(connect_or_get_client(lxd_service, host), host)
        if _known_incus(client):
            entry = client.api.certificates[safe_segment(identity_id)].get(timeout=DAEMON_TIMEOUT).json().get('metadata') or {}
            if entry.get('fingerprint') != identity_id:
                # The daemon resolves a prefix; only the exact entry is the one asked for.
                raise HTTPException(status_code=404, detail=f"Identity {identity_id} not found")
            return _certificate_row(entry, host)
        identity_data = _identity_record(client, identity_id, auth_type)
        # Same shape as the list route: auth_type is derived from the type, and node is the
        # host validated above.
        return IdentityInfo(
            id=identity_data.get('id', ''),
            name=identity_data.get('name', ''),
            type=identity_data.get('type', ''),
            auth_type=_get_auth_type_from_type(identity_data.get('type', '')),
            groups=identity_data.get('groups') or [],
            node=host,
            engine=client_identities.LXD,
            restricted=None,
            projects=None,
        )

    try:
        return await run_peer_read(_read, peer=host, label=f"identity.read[{host}]")
    except HTTPException:
        raise
    except Exception as e:
        raise _permission_error(e, host, "reading the identity", "Identity", identity_id) from None


class _NoGroupsHere(Exception):
    """The node turned out to be Incus once connected, so it is reported as unsupported."""


def _fetch_groups_for_node(lxd_service: LXDService, node_name: str) -> NodeRead[GroupInfo]:
    """One cluster's groups. Runs in the thread pool."""
    client = lxd_service.connection_manager.get_client(node_name)

    # If client is None, try to reconnect
    if client is None:
        logger.info(f"Reconnecting to {node_name} for groups list")
        try:
            client = lxd_service.cert_manager.connect_with_vault_cert(node_name, connection_manager=lxd_service.connection_manager)
        except Exception as e:
            # important: raise so the caller names the node as unreachable; returning would
            # read as a node with no groups.
            logger.warning(f"Failed to reconnect to {node_name}: {e}")
            raise LXDConnectionError(f"Could not connect to {node_name}") from e
        if client is None:
            # important: raise for the same reason; a bare collection would read as a
            # cluster with no groups.
            raise LXDConnectionError(f"Could not connect to {node_name}")
    if _known_incus(client):
        raise _NoGroupsHere(node_name)

    # Use recursion=1 to get full details in one call
    response = client.api.auth.groups.get(params={'recursion': '1'}, timeout=(5, 30))
    read: NodeRead[GroupInfo] = NodeRead()
    for group_data in response.json().get('metadata') or []:
        if not isinstance(group_data, dict):
            continue
        try:
            identities_dict = group_data.get('identities') or {}

            # LXD returns identities as nested dict: {auth_type: [ids]}
            # Preserve the structure for frontend
            tls_identities = []
            oidc_identities = []
            if isinstance(identities_dict, dict):
                tls_identities = identities_dict.get('tls') or []
                oidc_identities = identities_dict.get('oidc') or []

            read.rows.append(GroupInfo(
                name=group_data.get('name') or '',
                description=group_data.get('description') or '',
                identities=GroupIdentities(tls=tls_identities, oidc=oidc_identities),
                permissions=group_data.get('permissions') or [],
                node=node_name
            ))
        except Exception as exc:  # noqa: BLE001 - one malformed row is named, not fatal
            read.lost(f"group {group_data.get('name', '?')}: {type(exc).__name__}")
    return read


# Group Endpoints
@groups_router.get(
    "",
    response_model=GroupListResponse,
    summary="List all groups",
    description="Get a list of all groups from connected clusters.",
)
async def list_groups(
    host: Optional[str] = Query(None, description="Filter by a specific cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """List all groups."""
    if host:
        verify_cluster_access(host)
        await verify_whole_cluster_access(host, db, user)
    try:
        # important: another party's groups and identities carry its project URLs and client
        # certificates, so a bounded caller reads them no more than it may change them.
        held = set() if host else await clusters_held_elsewhere(
            [*lxd_service.connection_manager.get_node_names(), *lxd_service.get_node_names()], db, user
        )
        nodes_to_query = [host] if host else [
            node for node in lxd_service.connection_manager.get_node_names() if node not in held
        ]
        # An Incus node has no /1.0/auth and answers 404, which would read as an unreachable
        # cluster. It is listed as unsupported instead, from what its pooled client already says.
        unsupported_nodes = [n for n in nodes_to_query if _pooled_is_incus(lxd_service, n)]
        nodes_to_query = [n for n in nodes_to_query if n not in unsupported_nodes]
        
        # Fetch groups from all nodes in parallel
        loop = asyncio.get_event_loop()
        tasks = [
            loop.run_in_executor(_executor, _fetch_groups_for_node, lxd_service, node_name)
            for node_name in nodes_to_query
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        # A worker with no pooled client only learns the engine inside the fan-out.
        found_incus = [n for n, r in zip(nodes_to_query, results) if isinstance(r, _NoGroupsHere)]
        if found_incus:
            unsupported_nodes += found_incus
            kept = [(n, r) for n, r in zip(nodes_to_query, results) if n not in found_incus]
            nodes_to_query, results = [n for n, _ in kept], [r for _, r in kept]

        # important: two things make a node absent, and both must be named. A node can fail
        # during the fan-out, or never be asked at all, because
        # connection_manager.get_node_names() returns only nodes with a live client while the
        # fleet is whatever Vault has registered. Naming only the first hides a dead cluster.
        unreachable_nodes: List[str] = (
            [] if host else [
                node for node in sorted(set(lxd_service.get_node_names()) - set(nodes_to_query) - set(unsupported_nodes))
                if node not in held
            ]
        )
        fan = collect(nodes_to_query, results, noun="groups")
        unreachable_nodes.extend(fan.unreachable_nodes)
        all_groups = fan.rows
        
        return GroupListResponse(
            total=len(all_groups),
            groups=all_groups,
            unsupported_nodes=unsupported_nodes,
            nodes=[node for node in lxd_service.connection_manager.get_node_names() if node not in held],
            unreachable_nodes=unreachable_nodes,
            partial_nodes=fan.partial_nodes,
            node_errors=complete_reasons(unreachable_nodes, fan.node_errors, partial=fan.partial_nodes),
        )
    except HTTPException:
        # A refusal or a 503 keeps its own status instead of becoming a 500.
        raise
    except Exception as e:
        logger.error(f"Error listing groups: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@groups_router.get(
    "/{group_name}",
    response_model=GroupInfo,
    summary="Get group details",
    description="Get detailed information about a specific group.",
)
async def get_group(
    group_name: str,
    host: str = Query(..., description="Target cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Get details for a specific group."""
    verify_cluster_access(host)
    await verify_whole_cluster_access(host, db, user)

    def _read() -> Dict[str, Any]:
        client = require_client(connect_or_get_client(lxd_service, host), host)
        _refuse_groups_on_incus(client, host)
        response = client.api.auth.groups[safe_segment(group_name)].get(timeout=DAEMON_TIMEOUT)
        if response.status_code != 200:
            raise HTTPException(status_code=404, detail=f"Group {group_name} not found")
        return response.json().get('metadata') or {}

    try:
        group_data = await run_peer_read(_read, peer=host, label=f"group.read[{host}]")
        # LXD returns identities as nested dict: {auth_type: [ids]}
        # Preserve the structure for frontend
        identities = group_data.get('identities')
        identities = identities if isinstance(identities, dict) else {}
        return GroupInfo(
            name=group_data.get('name', ''),
            description=group_data.get('description', ''),
            identities=GroupIdentities(tls=identities.get('tls') or [], oidc=identities.get('oidc') or []),
            permissions=group_data.get('permissions') or [],
            node=host
        )
    except HTTPException:
        raise
    except Exception as e:
        raise _permission_error(e, host, "reading the group", "Group", group_name) from None


@groups_router.post(
    "",
    response_model=dict,
    summary="Create group",
    description="Create a new group.",
)
@audited_write("lxd.group.create", "lxd_group", target="name")
async def create_group(
    name: str = Body(..., description="Group name"),
    description: str = Body("", description="Group description"),
    permissions: List[Dict[str, Any]] = Body(
        default_factory=list, max_length=MAX_GROUP_PERMISSIONS, description="Group permissions"
    ),
    host: str = Query(..., description="Target cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Create a new group."""
    verify_cluster_access(host)
    await verify_whole_cluster_access(host, db, user)
    current_write().details.update(permissions=len(permissions))

    def _create(client: Any) -> Dict[str, Any]:
        client.api.auth.groups.post(
            json={"name": name, "description": description, "permissions": permissions}, timeout=DAEMON_TIMEOUT
        )
        return {
            "success": True,
            "message": f"Group {name} created successfully"
        }

    return await _write_permissions(
        _create,
        lxd_service=lxd_service, host=host, db=db, user=user,
        action="creating the group", noun="Group", name=name,
    )


class GroupUpdateRequest(BaseModel):
    """Request to update a group."""
    description: Optional[str] = Field(None, description="Group description")
    permissions: Optional[List[Dict[str, Any]]] = Field(
        None, max_length=MAX_GROUP_PERMISSIONS, description="Group permissions"
    )


@groups_router.patch(
    "/{group_name}",
    response_model=dict,
    summary="Update group",
    description="Update an existing group's description and/or permissions.",
)
@audited_write("lxd.group.update", "lxd_group", target="group_name")
async def update_group(
    group_name: str,
    request: GroupUpdateRequest,
    host: str = Query(..., description="Target cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Update a group's description and/or permissions.

    Permissions are cleared and added back one at a time (services/lxd/group_permissions.py). One
    LXD refuses is skipped, and the answer names it in `not_saved`.
    """
    verify_cluster_access(host)
    await verify_whole_cluster_access(host, db, user)
    wanted = request.permissions
    current_write().details.update(
        fields=[f for f, value in (("description", request.description), ("permissions", wanted)) if value is not None]
    )

    def _update(client: Any) -> Dict[str, Any]:
        if wanted is None:
            if request.description is None:
                return {
                    "success": True,
                    "message": f"No changes to update for group {group_name}"
                }
            set_description(client, group_name, request.description)
            return {
                "success": True,
                "message": f"Group {group_name} updated successfully"
            }
        not_saved = replace_permissions(client, group_name, wanted, request.description)
        saved = len(wanted) - len(not_saved)
        current_write().details.update(permissions=saved, not_saved=len(not_saved))
        message = f"Group {group_name} updated successfully with {saved} permissions"
        if not_saved:
            message = f"Group {group_name} was saved with {saved} of {len(wanted)} permissions; LXD did not accept the rest"
        return {
            "success": True,
            "message": message,
            "not_saved": not_saved,
        }

    return await _write_permissions(
        _update,
        lxd_service=lxd_service, host=host, db=db, user=user,
        action="updating the group", noun="Group", name=group_name,
        wall_seconds=PERMISSION_WRITE_WALL_SECONDS + SECONDS_PER_PERMISSION * len(wanted or []),
    )


@groups_router.delete(
    "/{group_name}",
    response_model=dict,
    summary="Delete group",
    description="Delete a group.",
)
@audited_write("lxd.group.delete", "lxd_group", target="group_name")
async def delete_group(
    group_name: str,
    host: str = Query(..., description="Target cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Delete a group."""
    verify_cluster_access(host)
    await verify_whole_cluster_access(host, db, user)

    def _delete(client: Any) -> Dict[str, Any]:
        client.api.auth.groups[safe_segment(group_name)].delete(timeout=DAEMON_TIMEOUT)
        return {
            "success": True,
            "message": f"Group {group_name} deleted successfully"
        }

    return await _write_permissions(
        _delete,
        lxd_service=lxd_service, host=host, db=db, user=user,
        action="deleting the group", noun="Group", name=group_name,
    )


@groups_router.post(
    "/{group_name}/identities",
    response_model=dict,
    summary="Add identity to group",
    description="Add a TLS or OIDC identity to a group.",
)
@audited_write("lxd.group.identity.add", "lxd_group", target="group_name")
async def add_identity_to_group(
    group_name: str,
    request: IdentityAddRequest,
    host: str = Query(..., description="Target cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Add an identity to a group by updating the identity's groups list."""
    verify_cluster_access(host)
    await verify_whole_cluster_access(host, db, user)
    identity_id = request.identity_id
    auth_type = request.auth_type.lower()
    current_write().details.update(identity=identity_id[:256], auth_type=auth_type[:16])

    def _add(client: Any) -> Dict[str, Any]:
        node = client.api.auth.identities[safe_segment(auth_type)][safe_segment(identity_id)]
        current_groups = (node.get(timeout=DAEMON_TIMEOUT).json().get('metadata') or {}).get('groups') or []
        if group_name in current_groups:
            return {
                "success": True,
                "message": f"Identity {identity_id} already exists in group {group_name}"
            }
        node.patch(json={"groups": current_groups + [group_name]}, timeout=DAEMON_TIMEOUT)
        return {
            "success": True,
            "message": f"Identity {identity_id} added to group {group_name}"
        }

    return await _write_permissions(
        _add,
        lxd_service=lxd_service, host=host, db=db, user=user,
        action="adding the identity", noun="Identity", name=identity_id,
    )


@groups_router.delete(
    "/{group_name}/identities/{auth_type}/{identity_id}",
    response_model=dict,
    summary="Remove identity from group",
    description="Remove a TLS or OIDC identity from a group.",
)
@audited_write("lxd.group.identity.remove", "lxd_group", target="group_name")
async def remove_identity_from_group(
    group_name: str,
    auth_type: str,
    identity_id: str,
    host: str = Query(..., description="Target cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Remove an identity from a group by updating the identity's groups list."""
    verify_cluster_access(host)
    await verify_whole_cluster_access(host, db, user)
    auth_type = auth_type.lower()
    current_write().details.update(identity=identity_id[:256], auth_type=auth_type[:16])

    def _remove(client: Any) -> Dict[str, Any]:
        node = client.api.auth.identities[safe_segment(auth_type)][safe_segment(identity_id)]
        current_groups = (node.get(timeout=DAEMON_TIMEOUT).json().get('metadata') or {}).get('groups') or []
        if group_name not in current_groups:
            return {
                "success": True,
                "message": f"Identity {identity_id} not found in group {group_name}"
            }
        # LXD requires every identity to belong to at least one group
        # Prevent removal if this is the only group
        if len(current_groups) == 1:
            raise HTTPException(
                status_code=400,
                detail="Cannot remove identity from its only group. Identity must belong to at least one group."
            )
        node.patch(json={"groups": [g for g in current_groups if g != group_name]}, timeout=DAEMON_TIMEOUT)
        return {
            "success": True,
            "message": f"Identity {identity_id} removed from group {group_name}"
        }

    return await _write_permissions(
        _remove,
        lxd_service=lxd_service, host=host, db=db, user=user,
        action="removing the identity", noun="Identity", name=identity_id,
    )


def _dashboard_fingerprints(cert_manager: Any, host: str) -> Set[str]:
    """Blocking. The fingerprints of the certificates Vault holds for this dashboard on `host`.

    Current and pending both count. Only "not there" (404) reads as absent: the certificates page
    reader treats every pending-read failure as no pending certificate, which here would leave a
    rotation's new certificate unprotected.
    """
    from app.core.vault_client import VaultClientError
    from app.services.lxd_certs.inspect import parse_certificate_pem

    held: Set[str] = set()
    for leaf in ("certs", "pending_certs"):
        try:
            pem = (cert_manager.vault.vault_read(f"{cert_manager.clusters_path}/{host}/{leaf}") or {}).get("client.crt")
        except VaultClientError as exc:
            if getattr(exc, "status_code", None) == 404:
                continue
            raise
        if pem:
            fingerprint = parse_certificate_pem(pem).get("fingerprint")
            if not fingerprint:
                raise ValueError(f"the {leaf} certificate for {host} could not be read")
            held.add(fingerprint)
    return held


def _delete_incus_certificate(lxd_service: LXDService, client: Any, host: str, fingerprint: str) -> Dict[str, Any]:
    """Blocking. Remove one client certificate from an Incus trust store, never the dashboard's own."""
    # important: removing a certificate this dashboard holds cuts it off the cluster, and only shell
    # access to the host could bring it back; deregistration is the intended way to do that. During
    # a regenerate or a rotation, Vault's current and pending certificates count as well as the one
    # this worker presents, and a failed read of them refuses the delete.
    try:
        held = _dashboard_fingerprints(lxd_service.cert_manager, host)
    except Exception:  # noqa: BLE001 - logged by the Vault client
        raise HTTPException(status_code=503, detail="The dashboard's own certificates could not be read; nothing was removed.")
    own = {lxd_service.connection_manager.active_certificate_fingerprint(host)} | held
    if fingerprint in own - {None}:
        raise HTTPException(
            status_code=409,
            detail={"error": "own_certificate", "message": "This is a certificate the dashboard uses on this cluster."},
        )
    try:
        entry = client.api.certificates[safe_segment(fingerprint)].get(timeout=(5, 30)).json().get('metadata') or {}
    except LXDAPIException:
        raise HTTPException(status_code=404, detail=f"Identity {fingerprint} not found")
    if entry.get('fingerprint') != fingerprint:
        raise HTTPException(status_code=404, detail=f"Identity {fingerprint} not found")
    if entry.get('type') != 'client':
        # A server entry is a cluster member's own certificate; removing it breaks the cluster.
        raise HTTPException(
            status_code=409,
            detail={"error": "not_a_client", "message": f"{entry.get('name') or fingerprint} is a {entry.get('type')} certificate, not a client."},
        )
    error = client_identities.delete_certificate(client, fingerprint)
    if error:
        raise HTTPException(status_code=502, detail=f"The cluster did not remove the certificate: {error}")
    logger.info(f"Deleted Incus certificate {fingerprint} from {host}")
    return {"success": True, "message": f"Identity {fingerprint} deleted successfully"}


@identities_router.delete(
    "/{auth_type}/{identity_id}",
    response_model=dict,
    summary="Delete identity",
    description="Delete a TLS or OIDC identity from the LXD server.",
)
@audited_write("lxd.identity.delete", "lxd_identity", target="identity_id")
async def delete_identity(
    auth_type: str,
    identity_id: str,
    host: str = Query(..., description="Target cluster"),
    lxd_service: LXDService = Depends(get_lxd_service),
    _: None = Depends(check_read_only_mode),
    db: AsyncSession = Depends(get_db),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Delete an identity from the LXD server."""
    verify_cluster_access(host)
    await verify_whole_cluster_access(host, db, user)
    current_write().details.update(auth_type=auth_type.lower()[:16])

    def _delete(client: Any) -> Dict[str, Any]:
        if _known_incus(client):
            return _delete_incus_certificate(lxd_service, client, host, identity_id)
        node = client.api.auth.identities[safe_segment(auth_type.lower())][safe_segment(identity_id)]
        node.get(timeout=DAEMON_TIMEOUT)
        logger.info(f"Deleting identity {identity_id} (type: {auth_type}) from {host}")
        node.delete(timeout=DAEMON_TIMEOUT)
        return {
            "success": True,
            "message": f"Identity {identity_id} deleted successfully"
        }

    return await _write_permissions(
        _delete,
        lxd_service=lxd_service, host=host, db=db, user=user,
        action="deleting the identity", noun="Identity", name=identity_id,
        groups_only=False,
    )
