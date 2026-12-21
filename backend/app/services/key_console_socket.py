"""The terminal and console sockets, when a console link opened them: the key's checks.

A person's socket is scoped by their email, checked for break-glass by email and re-read from
Authentik every minute (ws_session_guard). None of that applies to a KeyConsolePrincipal, so the
endpoints branch here instead. On connect: the console session still exists and names this
socket's target, the key may still open it (services/key_console_gate.py), the instance is still
the one the link was minted for, and no migration fences the instance. While open: the same key
check every minute, and a hard close when the session's lifetime runs out.
"""

import asyncio
import logging
import random
import time
import uuid
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from fastapi import HTTPException, WebSocket

from app.core import console_launch, ws_close
from app.core.blocking import report_late_failure
from app.core.console_launch import ConsoleSubject, KeyConsolePrincipal
from app.core.org_scope import set_org_scope_for_key_socket
from app.core.ws_ticket import SPICE_CHANNELS
from app.core.ws_ticket_store import TicketStoreUnavailable
from app.services import key_console_gate, key_console_instance
from app.services.migration_fence import MigrationFenceConflict, assert_instance_not_migration_fenced
from app.services.session_models import KeyActor
from app.services.session_registry import get_session_registry
from app.services.ws_session_guard import MAX_CONSECUTIVE_ERRORS, REAUTHORIZE_SECONDS

logger = logging.getLogger(__name__)

USER_ROLE = "integration"

# One tab per link: a SPICE display is SPICE_CHANNELS sockets, and a reconnect may overlap the
# display it replaces. Each socket is an LXD operation and a re-check, so a link holding more is
# being used to open sockets, not to show a console. Held as leases the re-check renews.
MAX_SOCKETS_PER_LINK = 2 * SPICE_CHANNELS
SOCKET_LEASE_SECONDS = 3 * REAUTHORIZE_SECONDS

# The instance read of the per-minute re-check, shared by every socket of one console session in
# this worker that re-checks within half an interval of it (a display's channels re-check together).
# The read runs on the pool every interactive session shares, so it must not grow with the sockets.
_identity_reads: Dict[str, Tuple[float, "asyncio.Future[None]"]] = {}


@dataclass(frozen=True)
class KeyAdmission:
    """What a key's socket is opened with, for the proxy and its audit records."""

    key_actor: KeyActor
    subject: ConsoleSubject
    target_organization_id: Optional[int]
    target_org_slug: Optional[str]
    socket_id: str


def key_actor(principal: KeyConsolePrincipal, subject: ConsoleSubject) -> KeyActor:
    """The actor of a key's session: the key, and the customer its session names (sealed in Redis,
    never carried by the socket ticket)."""
    return KeyActor(
        api_key_id=principal.key_id,
        app_name=principal.app_name,
        subject_external_id=subject.external_id,
        subject_email=subject.email,
    )


class _Refused(Exception):
    """`reason` closes a socket that asks to open; an open one closes with access_revoked:`revoked`."""

    def __init__(self, code: int, reason: str, *, revoked: str = "access_ended") -> None:
        super().__init__(reason)
        self.code, self.reason, self.revoked = code, reason, revoked


async def _check(principal: KeyConsolePrincipal) -> console_launch.KeyConsoleGrant:
    """The session, then the key. Raises _Refused with the close a refusal deserves.

    A key that may no longer open the console ends the session too (console_launch.end_session).
    """
    try:
        grant = await console_launch.read_session_digest(principal.session_digest)
    except TicketStoreUnavailable:
        raise _Refused(ws_close.SERVER, "upstream_unavailable") from None
    if grant is None or grant.expires_at is None or grant.expires_at <= time.time():
        raise _Refused(ws_close.AUTH, "session_ended")
    if grant.key_id != principal.key_id or grant.target != principal.target or grant.kind != principal.kind:
        # Cannot happen for a ticket this server signed; refused rather than trusted.
        raise _Refused(ws_close.AUTH, "ticket_invalid")
    try:
        await key_console_gate.check_key_console(
            principal.key_id, cluster_id=str(principal.target.host),
            project=str(principal.target.project), marker=principal.credential_marker,
        )
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise _Refused(ws_close.SERVER, "upstream_unavailable") from None
        await console_launch.end_session(principal.session_digest)
        raise _Refused(ws_close.FORBIDDEN, "forbidden") from None
    return grant


async def _same_instance(principal: KeyConsolePrincipal, grant: console_launch.KeyConsoleGrant) -> None:
    """The instance under this name is still the one the link was minted for."""
    if not grant.instance_uuid:
        return
    target = principal.target
    try:
        facts = await key_console_instance.instance_facts(str(target.host), str(target.project), str(target.instance))
    except HTTPException as exc:
        if exc.status_code >= 500:
            raise _Refused(ws_close.SERVER, "upstream_unavailable") from None
        await console_launch.end_session(principal.session_digest)
        raise _Refused(ws_close.FORBIDDEN, "forbidden", revoked="instance_replaced") from None
    if facts.uuid is not None and facts.uuid != grant.instance_uuid:
        logger.warning("Console link for %s names an instance that was replaced", principal.label)
        await console_launch.end_session(principal.session_digest)
        raise _Refused(ws_close.FORBIDDEN, "forbidden", revoked="instance_replaced")


async def admit(websocket: WebSocket, principal: KeyConsolePrincipal, *, label: str) -> Optional[KeyAdmission]:
    """Run the key's connect checks. On a refusal the socket is closed and None returned.

    ws_auth already held the ticket to this socket's kind and target, so `principal.target` is
    the instance the socket names.
    """
    host, project = str(principal.target.host), str(principal.target.project)
    try:
        grant = await _check(principal)
        await _same_instance(principal, grant)
    except _Refused as refusal:
        logger.warning("%s refused for %s: %s", label, principal.label, refusal.reason)
        await ws_close.refuse(websocket, refusal.code, refusal.reason)
        return None
    set_org_scope_for_key_socket(host, project)
    try:
        await assert_instance_not_migration_fenced(
            cluster_id=host, project=project, instance_name=str(principal.target.instance),
        )
    except MigrationFenceConflict:
        await ws_close.refuse(websocket, ws_close.FENCED, "migration_fenced")
        return None
    org_id, org_slug = await key_console_gate.cluster_org(host)
    socket_id = uuid.uuid4().hex
    if not await get_session_registry().hold_link_socket(
        principal.session_digest, socket_id, cap=MAX_SOCKETS_PER_LINK, lease_seconds=SOCKET_LEASE_SECONDS,
    ):
        logger.warning("Refused a socket for %s: its link already holds %d", principal.label, MAX_SOCKETS_PER_LINK)
        await ws_close.refuse(websocket, ws_close.POLICY, "too_many_sockets")
        return None
    return KeyAdmission(
        key_actor=key_actor(principal, grant.subject), subject=grant.subject,
        target_organization_id=org_id, target_org_slug=org_slug, socket_id=socket_id,
    )


async def release(principal: KeyConsolePrincipal, admission: KeyAdmission) -> None:
    """Give back the place admit() held for this socket."""
    await get_session_registry().release_link_socket(principal.session_digest, admission.socket_id)


async def _same_instance_shared(
    principal: KeyConsolePrincipal, grant: console_launch.KeyConsoleGrant, interval: float,
) -> None:
    now = time.monotonic()
    for digest, (at, _) in list(_identity_reads.items()):
        if now - at > interval:
            _identity_reads.pop(digest, None)
    entry = _identity_reads.get(principal.session_digest)
    if entry is None or now - entry[0] > interval / 2:
        entry = (now, asyncio.ensure_future(_same_instance(principal, grant)))
        _identity_reads[principal.session_digest] = entry
    try:
        await asyncio.shield(entry[1])
    except asyncio.CancelledError:
        report_late_failure(entry[1], "console link identity check")
        raise


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    ws_close.note_server_close(websocket, reason)
    try:
        await websocket.close(code=code, reason=reason)
    except Exception:  # noqa: BLE001 - the socket may already be gone
        pass


async def reauthorize_while_open(
    websocket: WebSocket,
    principal: KeyConsolePrincipal,
    *,
    label: str,
    interval: float = REAUTHORIZE_SECONDS,
    socket_id: Optional[str] = None,
) -> None:
    """Re-check the key and the instance every `interval`, and close the socket when the session's
    lifetime ends.

    A refusal closes with 4403 access_revoked:access_ended, an instance deleted or replaced under
    the same name with 4403 access_revoked:instance_replaced, the end of the session with 4401
    session_ended. A Vault, Redis or cluster outage does not close it; five failed checks in a row
    close it with 1011, as for a person's socket. Each check renews the socket's place
    (``socket_id``, from admit) and starts a little early, so the sockets of many links spread out.
    """
    errors = 0
    while True:
        remaining = principal.expires_at - time.time()
        if remaining > 0:
            await asyncio.sleep(min(interval * random.uniform(0.85, 1.0), remaining))
        if principal.expires_at <= time.time():
            logger.info("Closing %s: its console session ended (%s)", label, principal.label)
            await _close(websocket, ws_close.AUTH, "session_ended")
            return
        try:
            await _same_instance_shared(principal, await _check(principal), interval)
            errors = 0
            if socket_id:
                await get_session_registry().hold_link_socket(
                    principal.session_digest, socket_id, cap=MAX_SOCKETS_PER_LINK, lease_seconds=SOCKET_LEASE_SECONDS,
                )
        except _Refused as refusal:
            if refusal.code == ws_close.SERVER:
                errors += 1
                logger.warning("Could not re-check %s (%d in a row)", label, errors)
            elif refusal.code == ws_close.AUTH:
                await _close(websocket, ws_close.AUTH, "session_ended")
                return
            else:
                logger.warning("Closing %s: %s may no longer open it (%s)", label, principal.label, refusal.revoked)
                await _close(websocket, ws_close.FORBIDDEN, f"access_revoked:{refusal.revoked}")
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - counted, closed after five in a row
            errors += 1
            logger.warning("Could not re-check %s (%d in a row): %s", label, errors, type(exc).__name__)
        if errors >= MAX_CONSECUTIVE_ERRORS:
            await _close(websocket, ws_close.SERVER, "reauthorize_failed")
            return
