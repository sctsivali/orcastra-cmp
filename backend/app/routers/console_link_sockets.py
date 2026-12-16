"""The two sockets a console-link page opens: a shell, and a serial console or SPICE display.

The URL carries the socket ticket and nothing else (core/ws_auth.ws_console_link). The instance,
cluster, project and console type come from the ticket the server signed, so the customer's browser
never holds where its instance lives. A person's ticket is refused here, and a key's ticket is
refused on the dashboard's own sockets, so each kind of caller has one road.

Each socket runs the key's checks on connect (services/key_console_socket.py), then the same proxy
a person gets, and re-checks the key every minute while open.
"""

import asyncio
import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, WebSocket

from app.core import ws_close
from app.core.config import get_settings
from app.core.console_launch import KeyConsolePrincipal
from app.core.ws_auth import refusal_of, ws_console_link
from app.services import key_console_socket
from app.services.console_proxy import ConsoleProxy
from app.services.instance_power_watch import wait_for_power_down
from app.services.terminal_proxy import TerminalProxy

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/console-launch", tags=["Console links"])


async def _relay(
    websocket: WebSocket, principal: KeyConsolePrincipal, admission: key_console_socket.KeyAdmission, label: str, proxy: Any,
) -> None:
    """Run the proxy while the key is re-checked every minute; either ending ends the other."""
    reauthorize = asyncio.create_task(
        key_console_socket.reauthorize_while_open(websocket, principal, label=label, socket_id=admission.socket_id),
    )
    try:
        await proxy.run()
    finally:
        reauthorize.cancel()
        await key_console_socket.release(principal, admission)


@router.websocket("/ws/terminal")
async def console_link_terminal(
    websocket: WebSocket,
    principal: Optional[KeyConsolePrincipal] = Depends(ws_console_link("terminal")),
) -> None:
    """A shell in the one instance the console link names."""
    if principal is None:
        # Accept, then close with a code the page reads (core/ws_close.py); a close before accept
        # reaches the browser as a bare 1006.
        await ws_close.refuse(websocket, *refusal_of(websocket))
        return
    from app.routers.integrations import _audit_key_action

    host, project = str(principal.target.host), str(principal.target.project)
    instance_name = str(principal.target.instance)
    label = f"terminal {instance_name}@{host}"
    admission = await key_console_socket.admit(websocket, principal, label=label)
    if admission is None:
        return
    await websocket.accept()
    logger.info("Terminal WebSocket connected: %s@%s %s", instance_name, host, principal.label)
    _audit_key_action(
        {"id": principal.key_id, "app_name": principal.app_name},
        action="integration.instance.console_open", target_id=instance_name, cluster_id=host,
        project=project, details={"kind": "terminal", "transport": "websocket", "subject": admission.subject.to_dict()},
        external_user_email=admission.subject.email,
        target_organization_id=admission.target_organization_id,
        target_organization_slug=admission.target_org_slug,
    )
    proxy = TerminalProxy(
        browser_ws=websocket,
        instance_name=instance_name,
        host=host,
        project=project,
        user_id="",
        user_email="",
        user_role=key_console_socket.USER_ROLE,
        target_organization_id=admission.target_organization_id,
        target_org_slug=admission.target_org_slug,
        key_actor=admission.key_actor,
    )
    await _relay(websocket, principal, admission, label, proxy)


@router.websocket("/ws/console")
async def console_link_console(
    websocket: WebSocket,
    principal: Optional[KeyConsolePrincipal] = Depends(ws_console_link("console")),
) -> None:
    """The serial console or one SPICE channel of the instance the console link names.

    A display opens one socket per channel, each with its own ticket; the tickets of one display
    share a group, which joins the channels to one LXD operation. ConsoleProxy writes the audit
    record (integration.instance.console_open for a key actor).
    """
    if principal is None:
        await ws_close.refuse(websocket, *refusal_of(websocket))
        return
    host, project = str(principal.target.host), str(principal.target.project)
    instance_name, console_type = str(principal.target.instance), str(principal.target.console_type or "vga")
    label = f"console {instance_name}@{host}"
    admission = await key_console_socket.admit(websocket, principal, label=label)
    if admission is None:
        return
    offered = websocket.scope.get("subprotocols") or []
    await websocket.accept(subprotocol="binary" if "binary" in offered else None)
    logger.info("Console WebSocket connected: %s@%s %s", instance_name, host, principal.label)
    proxy = ConsoleProxy(
        browser_ws=websocket,
        instance_name=instance_name,
        host=host,
        project=project,
        console_type=console_type,
        user_id="",
        user_email="",
        user_role=key_console_socket.USER_ROLE,
        target_organization_id=admission.target_organization_id,
        target_org_slug=admission.target_org_slug,
        key_actor=admission.key_actor,
        group=getattr(websocket.state, "ws_ticket_group", None),
        share_operation=get_settings().console_shared_spice_operation,
        watch_power=wait_for_power_down,
    )
    await _relay(websocket, principal, admission, label, proxy)
    logger.info("Console WebSocket closed: %s@%s", instance_name, host)
