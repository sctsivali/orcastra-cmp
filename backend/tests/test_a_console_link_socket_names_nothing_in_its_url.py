# ruff: noqa: F811 - `world` is the shared fixture, imported by name and taken as a parameter
"""The customer's browser never learns which cluster or project its instance lives on.

A console-link page used to receive the cluster id and project name from redeem and put them in its
socket URLs, because the sockets checked the ticket's target against the URL. Those names describe
the operator's estate (a cluster named after a site, a project named after another customer), and a
customer has no use for them. The page now opens two key-only sockets whose URL carries the ticket
alone: the target comes from the ticket the server signed. A person's sockets refuse a key's ticket
and the key's sockets refuse a person's, so each has one road.
"""

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest
from starlette.websockets import WebSocketState

from app.core import ws_close
from app.core.console_launch import KeyConsolePrincipal
from app.core.ws_auth import ws_console_link, ws_user
from app.core.ws_ticket import TicketClaims, WsTarget
from app.core.ws_ticket_store import get_ws_ticket_store
from tests._console_link_world import (
    CLUSTER, CONTAINER, PROJECT, VM, World, client, open_session,
    world,  # noqa: F401 - the fixture
)


def _settings() -> SimpleNamespace:
    return SimpleNamespace(auth_enabled=True, authentik_issuer="https://idp.invalid/", ws_query_token_enabled=False,
                           auth_jwt_leeway_seconds=0)


class Socket:
    def __init__(self, query: Dict[str, str], path: Optional[Dict[str, str]] = None) -> None:
        self.query_params = query
        self.path_params = path or {}
        self.state = SimpleNamespace()
        self.scope: Dict[str, Any] = {}
        self.application_state = WebSocketState.CONNECTING
        self.closed: List[Tuple[int, str]] = []


def _tickets(world: World, **extra: Any) -> List[str]:
    http = client(world)
    session = open_session(http, **extra)
    data = http.post("/api/v1/console-launch/tickets", json={"session": session["session"]}).json()
    return data["tickets"] or [data["ticket"]]


def _link(kind: str, socket: Socket) -> Optional[KeyConsolePrincipal]:
    return asyncio.run(ws_console_link(kind)(socket))


def _person_ticket(kind: str = "terminal") -> str:
    claims = TicketClaims(
        kind=kind, target=WsTarget(host=CLUSTER, project=PROJECT, instance=CONTAINER), user_id="u-1",
        email="op@example.test", name="Op", groups=("role_admin",), roles=("admin",), claims={},
        session_exp=time.time() + 600, minted_at=time.time(),
    )
    return asyncio.run(get_ws_ticket_store().mint("u-1", claims.to_json()))


def test_redeem_tells_the_browser_nothing_about_where_the_instance_lives(world: World) -> None:
    session = open_session(client(world))
    assert "cluster_id" not in session and "project" not in session
    body = json.dumps(session)
    assert CLUSTER not in body and PROJECT not in body
    assert session["instance"] == CONTAINER


def test_a_key_ticket_opens_its_socket_with_nothing_but_the_ticket_in_the_url(world: World) -> None:
    [ticket] = _tickets(world)
    principal = _link("terminal", Socket({"ticket": ticket}))
    assert isinstance(principal, KeyConsolePrincipal)
    assert (principal.target.host, principal.target.project, principal.target.instance) == (CLUSTER, PROJECT, CONTAINER)


def test_a_display_ticket_opens_the_console_socket_for_its_display(world: World) -> None:
    tickets = _tickets(world, instance=VM, kind="console")
    principal = _link("console", Socket({"ticket": tickets[0]}))
    assert isinstance(principal, KeyConsolePrincipal) and principal.target.console_type == "vga"


def test_what_the_url_says_about_a_target_is_ignored(world: World) -> None:
    [ticket] = _tickets(world)
    principal = _link("terminal", Socket({"ticket": ticket, "host": "lab-2", "project": "tenant-b"}, {"instance_name": "x"}))
    assert isinstance(principal, KeyConsolePrincipal) and principal.target.host == CLUSTER


def test_a_key_ticket_is_refused_on_a_persons_socket(world: World) -> None:
    [ticket] = _tickets(world)
    socket = Socket({"ticket": ticket, "host": CLUSTER, "project": PROJECT}, {"instance_name": CONTAINER})
    assert asyncio.run(ws_user("terminal")(socket, _settings())) is None
    assert socket.state.ws_refusal == (ws_close.AUTH, "ticket_invalid")


def test_a_persons_ticket_is_refused_on_a_console_link_socket(world: World) -> None:
    socket = Socket({"ticket": _person_ticket()})
    assert _link("terminal", socket) is None
    assert socket.state.ws_refusal == (ws_close.AUTH, "ticket_invalid")


@pytest.mark.parametrize("kind, other", [("terminal", "console"), ("console", "terminal")])
def test_a_ticket_opens_only_the_socket_of_its_kind(world: World, kind: str, other: str) -> None:
    extra = {"instance": VM, "kind": "console"} if kind == "console" else {}
    ticket = _tickets(world, **extra)[0]
    socket = Socket({"ticket": ticket})
    assert _link(other, socket) is None
    assert socket.state.ws_refusal == (ws_close.AUTH, "ticket_invalid")


def test_a_spent_ticket_opens_nothing(world: World) -> None:
    [ticket] = _tickets(world)
    assert _link("terminal", Socket({"ticket": ticket})) is not None
    socket = Socket({"ticket": ticket})
    assert _link("terminal", socket) is None and socket.state.ws_refusal == (ws_close.AUTH, "ticket_invalid")


def test_no_ticket_or_a_token_beside_it_is_refused(world: World) -> None:
    bare = Socket({})
    assert _link("terminal", bare) is None and bare.state.ws_refusal == (ws_close.AUTH, "auth_required")
    [ticket] = _tickets(world)
    with_token = Socket({"ticket": ticket, "token": "x"})
    assert _link("terminal", with_token) is None and with_token.state.ws_refusal == (ws_close.AUTH, "token_refused")


def test_the_customer_sockets_are_served_under_the_console_link_path() -> None:
    from app.routers.console_link_sockets import router

    paths = {route.path for route in router.routes}
    assert paths == {"/console-launch/ws/terminal", "/console-launch/ws/console"}
