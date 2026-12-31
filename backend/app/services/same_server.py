"""Whether a registration names a server that is already registered under another Cluster ID.

A Cluster ID is typed, so it does not say which server it belongs to. The address does, and so does
the certificate the server presents: every member of a cluster presents the same one, and it stays the
same however the address is written.

A publicly trusted certificate is left out, because one wildcard certificate can sit on several
servers. Such a server, and one that does not answer, is recognized by its address alone. A cloned
machine can present the certificate of the one it was copied from, so an Administrator may register a
server that looks the same.

important: an address is typed too, so a registration alone proves nothing about who runs the server.
Only an answer the server gave to a trusted certificate does. Until then nobody is sent to the people
behind it: an impostor could register a stranger's server and wait for its owner to ask for access.
"""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Literal, Mapping, NoReturn, Optional, Set

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import AuthenticatedUser
from app.core.cluster_endpoints import ClusterEndpointRefused, require_cluster_endpoint
from app.core.blocking import BlockingPoolFull, BlockingTimeout, run_blocking
from app.core.vault_client import VaultClientError
from app.services.activity_logger import get_activity_logger
from app.services.lxd_certs import pinning
from app.services.shared_cluster_audit import _dialect_name, take_advisory_lock

logger = logging.getLogger(__name__)
activity_logger = get_activity_logger()

CODE = "server_already_registered"
# Two handshakes, each bounded over every address of the name, and the name lookup before them.
HANDSHAKE_SECONDS = 5.0
LOOK_SECONDS = 15.0
# How long a registration waits for another one of the same server.
WAIT_SECONDS = 30.0

# A pool of its own: the servers here are whatever somebody typed, and one that never answers must
# not take a thread from the clusters that are registered.
_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="registration-server")
_PER_PERSON = 2
# Other registrations of the same server wait while the records are read, so all of them share one deadline.
READ_SECONDS = 15.0
_READERS = 4


@dataclass(frozen=True)
class Server:
    address: str
    # None when the server did not answer or its certificate is publicly trusted.
    certificate: Optional[str] = None
    # Whether it ever answered a trusted certificate. Always False for one just looked at.
    trusted: bool = False


@dataclass(frozen=True)
class Match:
    cluster_id: str
    by: Literal["address", "certificate"]
    trusted: bool


def _refuse(message: str, *, code: str = CODE, status_code: int = status.HTTP_409_CONFLICT, **extra: Any) -> NoReturn:
    raise HTTPException(status_code=status_code, detail={"error": code, "message": message, **extra})


def _look(endpoint: str) -> Server:
    require_cluster_endpoint(endpoint)
    presented = pinning.fetch_server_fingerprint(endpoint, total=HANDSHAKE_SECONDS)
    if presented and pinning.fetch_public_ca_fingerprint(endpoint, total=HANDSHAKE_SECONDS, any_name=True) == presented:
        presented = None
    return Server(pinning.endpoint_address(endpoint), presented)


async def look(endpoint: str, user: AuthenticatedUser) -> Server:
    """What this endpoint is. One that does not answer in time is known by its address alone."""
    try:
        return await run_blocking(
            _look, endpoint, timeout=LOOK_SECONDS, label="registration.server", executor=_POOL, max_in_flight=12,
            concurrency_key=(user.email or user.user_id or "").lower(), max_in_flight_per_key=_PER_PERSON,
        )
    except ClusterEndpointRefused as refused:
        _refuse(str(refused), code="endpoint_refused", status_code=status.HTTP_422_UNPROCESSABLE_ENTITY)
    except BlockingTimeout:
        return Server(pinning.endpoint_address(endpoint))
    except BlockingPoolFull:
        _refuse(
            "Other servers are still being checked. Try again in a moment.",
            code="server_registration_busy", status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        )


def _stored(metadata: Mapping[str, Any]) -> Optional[Server]:
    endpoint = metadata.get("endpoint")
    if not endpoint:
        return None
    try:
        address = pinning.endpoint_address(str(endpoint))
    except ValueError:
        return None
    pin = pinning.PinState.from_metadata(metadata)
    confirmed = metadata.get(pinning.CONFIRMED_FIELD)
    if confirmed is None and pin is not None and isinstance(metadata.get("clustered"), bool):
        # Trusted before that field existed: the same request wrote `clustered`, held to the pin.
        confirmed = pin.fingerprint
    seen_at = str(metadata.get(pinning.SEEN_AT_FIELD) or "")
    if pin is None or seen_at > str(metadata.get(pinning.PINNED_AT_FIELD) or ""):
        # Registered again since the pin was taken, on another server perhaps.
        seen = metadata.get(pinning.SEEN_FIELD) or None
        return Server(address, seen, trusted=seen is not None and seen == confirmed)
    return Server(
        address, None if pin.trust == pinning.TRUST_PUBLIC_CA else pin.fingerprint, trusted=pin.accepts(confirmed)
    )


def _alike(one: Server, other: Server) -> Optional[Literal["address", "certificate"]]:
    if one.address == other.address:
        return "address"
    if one.certificate and one.certificate == other.certificate:
        return "certificate"
    return None


def _match(cluster_id: str, server: Server, known: Server) -> Optional[Match]:
    by = _alike(server, known)
    if by is None:
        return None
    # An address passes to another server, and what the one before it trusted says nothing about that.
    same = server.certificate is None or server.certificate == known.certificate
    return Match(cluster_id, by, trusted=known.trusted and same)


def _unreadable() -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="The cluster registry could not be read. Try again in a moment.",
    )


async def registered_clusters(cert_manager: Any) -> List[str]:
    """Every registered id, from Vault itself, or 503.

    important: a remembered registry could call a deregistered id live, or miss one just added.
    """
    read = await asyncio.to_thread(cert_manager.read_registry, False)
    if getattr(read, "source", None) != "vault":
        _unreadable()
    return list(read.cluster_ids)


async def _still_somebodys(db: AsyncSession, cluster_ids: Iterable[str]) -> Set[str]:
    """The ids with a live registration or a holder.

    A registration that failed after its record was written leaves only the record. Nobody can see or
    remove that cluster, so it must not keep its owner's server from being registered.
    """
    from app.models.cluster_registration_models import ClusterRegistration, ClusterRegistrationAdoption
    from app.models.db_models import OrganizationCluster

    wanted = sorted(cluster_ids)
    if await db.get(ClusterRegistrationAdoption, 1) is None:
        # Clusters from before registrations were recorded may still be without one.
        return set(wanted)
    live = select(ClusterRegistration.cluster_id).where(
        ClusterRegistration.cluster_id.in_(wanted), ClusterRegistration.ended_at.is_(None)
    )
    held = select(OrganizationCluster.cluster_id).where(OrganizationCluster.cluster_id.in_(wanted))
    return set((await db.execute(live.union(held))).scalars().all())


async def _servers(cert_manager: Any, cluster_ids: Iterable[str]) -> Dict[str, Server]:
    gate = asyncio.Semaphore(_READERS)

    async def _read(cluster_id: str) -> tuple[str, Optional[Server]]:
        async with gate:
            return cluster_id, _stored(await asyncio.to_thread(cert_manager.stored_metadata, cluster_id))

    try:
        found = await asyncio.wait_for(asyncio.gather(*map(_read, sorted(cluster_ids))), READ_SECONDS)
    except (VaultClientError, asyncio.TimeoutError) as exc:
        # A record nobody could read may be this very server, so it cannot count as another one.
        logger.error("Could not compare a server with the registered ones: %s", exc or "Vault took too long")
        _unreadable()
    return {cluster_id: server for cluster_id, server in found if server is not None}


async def hold(db: AsyncSession, server: Server) -> None:
    """Make other registrations of this server wait for the caller's transaction.

    important: read the registry after this. Two people registering one server under two ids would
    otherwise both find it new.
    """
    if _dialect_name(db) != "postgresql":
        return
    # Always in the same order, so two registrations never wait for each other. No cluster id has a
    # colon, so these names never meet a cluster's own lock.
    for name in sorted(filter(None, (server.address, server.certificate))):
        if not await take_advisory_lock(db, f"server:{name}", WAIT_SECONDS):
            _refuse(
                "Another registration of this server is still running. Try again in a moment.",
                code="server_registration_busy", status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )


async def refuse_a_second_registration(
    db: AsyncSession,
    user: AuthenticatedUser,
    cert_manager: Any,
    *,
    cluster_id: str,
    server: Server,
    registered: Iterable[str],
    confirmed: bool = False,
) -> Dict[str, Any]:
    """What the cluster's record keeps about its server, or 409 when that server is registered under
    another id and no Administrator confirmed it is a different one.

    The other cluster is named only to someone who already reaches it.
    """
    from app.core.org_scope import get_user_allowed_clusters
    from app.core.rbac import Role, get_highest_role, resolve_roles
    from app.core.view_only import viewer_projects

    somebodys = await _still_somebodys(db, registered)
    servers = await _servers(cert_manager, somebodys | ({cluster_id} & set(registered)))
    before = servers.pop(cluster_id, None)
    kept = _record_of(server, before)
    matches = [
        match for other, known in servers.items() if (match := _match(other, server, known))
        # Registering a cluster again on a server it already shared changes nothing.
        and not (before and before.trusted and _alike(before, known))
    ]
    if not matches:
        return kept
    names = [match.cluster_id for match in matches]
    if get_highest_role(resolve_roles(user)) == Role.ADMIN:
        if confirmed:
            # No host on the record: with one it would reach that cluster's people, and it names another.
            activity_logger.log_activity(
                action="cluster.register.same_server", target_type="cluster", target_id=cluster_id,
                details={"same_as": names},
            )
            return kept
        _refuse(
            f"This server looks like one that is already registered as {', '.join(names)}. "
            "Register it again only if it is a different server, such as a copy of that machine.",
            same_as=[{"cluster_id": m.cluster_id, "by": m.by, "trusted": m.trusted} for m in matches],
        )
    allowed = await get_user_allowed_clusters(user, db)
    viewed = await viewer_projects(db, user.email or "", besides=allowed or ())
    # One they hold comes before one they may only look at.
    reached = [n for n in names if allowed is None or n in allowed] + [n for n in names if n in viewed]
    if reached:
        _refuse(
            f"This server is already registered as {reached[0]}, which is in your Clusters list.",
            cluster_id=reached[0], view_only=reached[0] in viewed,
        )
    if not any(match.trusted for match in matches):
        _refuse_unconfirmed()
    _refuse("This server is already registered under another Cluster ID. Ask the people who run it for access.")


def _refuse_unconfirmed() -> NoReturn:
    _refuse(
        "Someone else registered this server under another Cluster ID, but the server never trusted that "
        "registration. If this is your server, ask an Administrator to remove it, then register again.",
        unconfirmed=True,
    )


def _record_of(server: Server, before: Optional[Server]) -> Dict[str, Any]:
    moved = before is not None and _alike(before, server) is None
    if not server.certificate and not moved:
        # Down right now, at the address it had: what is known about it still holds.
        return {}
    return {
        pinning.SEEN_FIELD: server.certificate or "",
        pinning.SEEN_AT_FIELD: datetime.now(timezone.utc).isoformat(),
    }


async def registered_as(cert_manager: Any, endpoint: str, user: AuthenticatedUser) -> List[str]:
    """The ids this endpoint's server is registered under, the ones at its address first.

    409 when it only ever was claimed: see the module's note on impostors.
    """
    server = await look(endpoint, user)
    servers = await _servers(cert_manager, await registered_clusters(cert_manager))
    matches = [match for name, known in servers.items() if (match := _match(name, server, known))]
    trusted = [match for match in matches if match.trusted]
    if matches and not trusted:
        _refuse_unconfirmed()
    return [match.cluster_id for match in sorted(trusted, key=lambda m: (m.by != "address", m.cluster_id))]
