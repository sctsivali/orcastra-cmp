# ruff: noqa: F811 - `world` is the shared fixture, imported by name and taken as a parameter
"""A socket opened from a console link answers to the key, not to a person, for as long as it is open.

The ticket from POST /console-launch/tickets names a key principal. It opens only the socket of
its kind and instance, never passes for a person, is scoped to its one cluster and project, and
is closed when the key loses access or the session's time is up.
"""

import asyncio
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest
from starlette.websockets import WebSocketState

from app.core import console_launch, org_scope, ws_close
from app.core.auth import AuthenticatedUser
from app.core.console_launch import KeyConsolePrincipal
from app.core.ws_auth import ws_user
from app.core.ws_ticket import TicketClaims
from app.core.ws_ticket_store import get_ws_ticket_store
from app.services import key_console_socket
from app.services.migration_fence import MigrationFenceConflict
from app.services.session_audit import _actor_columns
from tests._console_link_world import (
    CLUSTER, CONTAINER, PROJECT, VM, World, client, make_key, open_session,
    world,  # noqa: F401 - the fixture
)


def _settings(tokens: bool = False) -> SimpleNamespace:
    return SimpleNamespace(auth_enabled=True, authentik_issuer="https://idp.invalid/", ws_query_token_enabled=tokens,
                           auth_jwt_leeway_seconds=0)


class Socket:
    """A socket as ws_user and the key helpers read it, recording how it was closed."""

    def __init__(self, query: Dict[str, str], instance: str, accepted: bool = False) -> None:
        self.query_params = query
        self.path_params = {"instance_name": instance}
        self.state = SimpleNamespace()
        self.scope: Dict[str, Any] = {}
        self.application_state = WebSocketState.CONNECTED if accepted else WebSocketState.CONNECTING
        self.closed: List[Tuple[int, str]] = []

    async def accept(self, subprotocol: Optional[str] = None) -> None:
        self.application_state = WebSocketState.CONNECTED

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed.append((code, reason))


def _terminal(ticket: str, instance: str = CONTAINER, **query: str) -> Socket:
    return Socket({"ticket": ticket, "host": CLUSTER, "project": PROJECT, **query}, instance)


def _console(ticket: str, instance: str = VM, console_type: str = "vga") -> Socket:
    return Socket({"ticket": ticket, "host": CLUSTER, "project": PROJECT, "console_type": console_type}, instance)


def _tickets(world: World, **extra: Any) -> List[str]:
    http = client(world)
    session = open_session(http, **extra)
    data = http.post("/api/v1/console-launch/tickets", json={"session": session["session"]}).json()
    return data["tickets"] or [data["ticket"]]


def _open(kind: str, socket: Socket, tokens: bool = False):
    return asyncio.run(ws_user(kind)(socket, _settings(tokens)))


def _principal(world: World, **extra: Any) -> KeyConsolePrincipal:
    [ticket] = _tickets(world, **extra)[:1]
    socket = _terminal(ticket) if extra.get("kind", "terminal") == "terminal" else _console(ticket, extra["instance"])
    principal = _open(extra.get("kind", "terminal"), socket)
    assert isinstance(principal, KeyConsolePrincipal)
    return principal


# ── the ticket ───────────────────────────────────────────────────────────────────────────────────

def test_a_key_ticket_opens_its_socket_as_the_key_never_a_person(world: World) -> None:
    [ticket] = _tickets(world)
    caller = _open("terminal", _terminal(ticket))

    assert isinstance(caller, KeyConsolePrincipal) and not isinstance(caller, AuthenticatedUser)
    assert caller.key_id == "oak_console" and caller.kind == "terminal"
    assert caller.subject.external_id == "whmcs-client-42"
    assert _open("terminal", _terminal(ticket)) is None, "a spent ticket opens nothing"


@pytest.mark.parametrize(
    "kind, socket",
    [
        ("terminal", lambda t: _terminal(t, instance="web-2")),
        ("terminal", lambda t: Socket({"ticket": t, "host": CLUSTER, "project": "tenant-b"}, CONTAINER)),
        ("terminal", lambda t: Socket({"ticket": t, "host": "lab-2", "project": PROJECT}, CONTAINER)),
        ("console", lambda t: _console(t, instance=CONTAINER, console_type="console")),
    ],
    ids=["other-instance", "other-project", "other-cluster", "other-kind"],
)
def test_a_key_ticket_opens_no_other_socket(world: World, kind, socket) -> None:
    [ticket] = _tickets(world)
    refused = socket(ticket)
    assert _open(kind, refused) is None
    assert refused.state.ws_refusal == (ws_close.AUTH, "ticket_invalid")


def test_a_display_ticket_opens_only_its_display(world: World) -> None:
    tickets = _tickets(world, instance=VM, kind="console")
    assert _open("console", _console(tickets[0], console_type="console")) is None, "vga ticket on the serial console"
    assert isinstance(_open("console", _console(tickets[1])), KeyConsolePrincipal)


def test_a_key_ticket_with_a_token_beside_it_is_refused(world: World) -> None:
    [ticket] = _tickets(world)
    socket = _terminal(ticket, token="anything")
    assert _open("terminal", socket) is None and socket.state.ws_refusal == (ws_close.AUTH, "token_refused")


def test_a_signed_ticket_naming_a_key_it_cannot_describe_opens_nothing(world: World) -> None:
    [ticket] = _tickets(world)
    claims = TicketClaims.from_json(asyncio.run(get_ws_ticket_store().redeem(ticket)))
    broken = TicketClaims.from_json(claims.to_json())
    broken.principal.pop("session")
    forged = asyncio.run(get_ws_ticket_store().mint("x", broken.to_json()))
    socket = _terminal(forged)
    assert _open("terminal", socket) is None and socket.state.ws_refusal == (ws_close.AUTH, "ticket_invalid")


# ── the connect ──────────────────────────────────────────────────────────────────────────────────

def test_an_admitted_socket_reaches_only_its_cluster_and_project(world: World) -> None:
    principal = _principal(world)

    async def admitted() -> Tuple[Any, Any, Any, Any]:
        # The scope lives in context variables, so it is read inside the same task.
        admission = await key_console_socket.admit(Socket({}, CONTAINER), principal, label="terminal")
        return (admission, org_scope.get_current_allowed_clusters(), org_scope.get_current_visible_projects(),
                org_scope.get_tenant_acl())

    admission, clusters, projects, acl = asyncio.run(admitted())
    assert admission is not None and admission.target_organization_id == 7
    assert admission.key_actor.api_key_id == "oak_console"
    assert admission.key_actor.subject_email == "customer@example.test"
    assert clusters == {CLUSTER} and projects == {CLUSTER: {PROJECT}} and acl is None


@pytest.mark.parametrize(
    "edit, code, reason",
    [
        (lambda w: w.change(key=make_key(is_revoked=True)), ws_close.FORBIDDEN, "forbidden"),
        (lambda w: w.change(key=make_key(capabilities=("inventory.read",))), ws_close.FORBIDDEN, "forbidden"),
        (lambda w: w.rotate(), ws_close.FORBIDDEN, "forbidden"),
        (lambda w: w.change(vault_down=True), ws_close.SERVER, "upstream_unavailable"),
    ],
    ids=["revoked", "capability-withdrawn", "secret-rotated", "vault-down"],
)
def test_a_socket_is_not_admitted_once_the_key_may_not(world: World, edit, code, reason) -> None:
    principal = _principal(world)
    edit(world)
    socket = Socket({}, CONTAINER)
    assert asyncio.run(key_console_socket.admit(socket, principal, label="terminal")) is None
    assert socket.closed == [(code, reason)]


def test_a_socket_after_the_session_ended_is_not_admitted(world: World, monkeypatch) -> None:
    principal = _principal(world)
    later = time.time() + 240 * 60 + 1
    monkeypatch.setattr(console_launch, "time", SimpleNamespace(time=lambda: later))
    monkeypatch.setattr(key_console_socket, "time", SimpleNamespace(time=lambda: later))
    socket = Socket({}, CONTAINER)
    assert asyncio.run(key_console_socket.admit(socket, principal, label="terminal")) is None
    assert socket.closed == [(ws_close.AUTH, "session_ended")]


def test_a_socket_into_an_instance_being_moved_is_not_admitted(world: World, monkeypatch) -> None:
    principal = _principal(world)

    async def fenced(**_: Any) -> None:
        raise MigrationFenceConflict()

    monkeypatch.setattr(key_console_socket, "assert_instance_not_migration_fenced", fenced)
    socket = Socket({}, CONTAINER)
    assert asyncio.run(key_console_socket.admit(socket, principal, label="terminal")) is None
    assert socket.closed == [(ws_close.FENCED, "migration_fenced")]


# ── while it is open ─────────────────────────────────────────────────────────────────────────────

def _watch(principal: KeyConsolePrincipal, socket: Socket, interval: float = 0.01) -> None:
    asyncio.run(asyncio.wait_for(
        key_console_socket.reauthorize_while_open(socket, principal, label="terminal", interval=interval), 5,
    ))


def test_an_open_socket_closes_when_the_key_is_revoked(world: World) -> None:
    principal = _principal(world)
    world.change(key=make_key(is_revoked=True))
    socket = Socket({}, CONTAINER, accepted=True)
    _watch(principal, socket)
    assert socket.closed == [(ws_close.FORBIDDEN, "access_revoked:access_ended")]


def test_an_open_socket_closes_when_its_session_ends(world: World) -> None:
    principal = _principal(world)
    ending = replace(principal, expires_at=time.time() + 0.05)
    socket = Socket({}, CONTAINER, accepted=True)
    _watch(ending, socket, interval=60)
    assert socket.closed == [(ws_close.AUTH, "session_ended")]


def test_an_open_socket_outlasts_a_short_outage_and_closes_after_five(world: World) -> None:
    principal = _principal(world)
    world.change(vault_down=True)
    socket = Socket({}, CONTAINER, accepted=True)
    _watch(principal, socket)
    assert socket.closed == [(ws_close.SERVER, "reauthorize_failed")]


# ── the record ───────────────────────────────────────────────────────────────────────────────────

def test_the_session_record_names_the_key_and_its_customer_and_no_person(world: World) -> None:
    principal = _principal(world)
    columns = _actor_columns("ignored", "ignored@example.test", key_console_socket.key_actor(principal))
    assert columns == {
        "user_id": None, "user_email": None, "api_key_id": "oak_console", "api_key_name": "qa-whmcs",
        "subject_external_id": "whmcs-client-42", "subject_email": "customer@example.test",
    }
    assert _actor_columns("u-1", "op@example.test", None) == {"user_id": "u-1", "user_email": "op@example.test"}
