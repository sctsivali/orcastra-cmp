# ruff: noqa: F811 - `world` is the shared fixture, imported by name and taken as a parameter
"""An integration key hands a customer one console, and only while the key still may.

Driven through the real routes: the key mints a one-time link for an instance in a project its
grant names, the customer's page spends it once for a session, and the session turns into socket
tickets for that one instance and kind. Every refusal a WHMCS module or a customer can meet is
here, and so is every change to the key between those steps.
"""

import time
from types import SimpleNamespace

import pytest

from app.core import console_launch
from app.core.sale_term import READ_ONLY
from app.core.ws_ticket import TicketClaims, WsTarget
from app.core.ws_ticket_store import TicketStoreUnavailable, WsTicketStore, get_ws_ticket_store
from app.services.key_paid_term import PURCHASE_CLUSTERS
from tests._console_link_world import (
    CLUSTER, CONTAINER, DASHBOARD, HEADERS, PROJECT, STOPPED, VM, World, body, client, make_key, mint, open_session,
    token_of, world,  # noqa: F401 - the fixture
)

MINT = "integration.instance.console_ticket"
LAUNCH = "integration.instance.console_launch"


def _code(response) -> str:
    detail = response.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else str(detail)


def _claims(ticket: str) -> TicketClaims:
    import asyncio

    raw = asyncio.run(get_ws_ticket_store().redeem(ticket))
    assert raw is not None
    return TicketClaims.from_json(raw)


# ── the link ─────────────────────────────────────────────────────────────────────────────────────

def test_a_key_mints_a_one_time_link_for_its_customer(world: World) -> None:
    response = mint(client(world))

    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()
    token = token_of(data["launch_url"])
    assert "?" not in data["launch_url"], "the token rides in the fragment, never a query a log keeps"
    assert data["expires_in"] == 60 and data["session_max_seconds"] == 240 * 60
    assert (data["kind"], data["instance"], data["instance_type"]) == ("terminal", CONTAINER, "container")
    [record] = world.actions(MINT)
    assert record["result"] == "success" and record["key_id"] == "oak_console"
    assert record["details"]["subject"] == {"external_id": "whmcs-client-42", "email": "customer@example.test"}
    assert record["external_user_email"] == "customer@example.test"
    assert token not in str(world.audit), "the link's token never reaches the audit trail"


@pytest.mark.parametrize(
    "instance, kind, asked, expected",
    [
        (VM, "console", None, "vga"),
        (CONTAINER, "console", None, "console"),
        (VM, "console", "console", "console"),
        (CONTAINER, "terminal", None, None),
    ],
)
def test_the_console_type_follows_the_instance(world: World, instance, kind, asked, expected) -> None:
    extra = {"console_type": asked} if asked else {}
    response = mint(client(world), instance=instance, kind=kind, **extra)
    assert response.status_code == 201, response.text
    assert response.json()["console_type"] == expected


def test_a_container_has_no_display(world: World) -> None:
    response = mint(client(world), instance=CONTAINER, kind="console", console_type="vga")
    assert response.status_code == 422 and _code(response) == "console_type_unavailable"


@pytest.mark.parametrize(
    "key, status, says",
    [
        (make_key(capabilities=None), 403, "console.open"),
        (make_key(capabilities=("inventory.read", "instance.exec")), 403, "console.open"),
        (make_key(projects=("tenant-b",)), 403, "project"),
        (make_key(permissions=("read",)), 403, ""),
        (make_key(cluster_permissions=[], _held_cluster_permissions=[{"cluster_id": CLUSTER}]), 404, "cluster_not_registered"),
        (make_key(**{PURCHASE_CLUSTERS: {CLUSTER: READ_ONLY}}), 403, "purchase_read_only"),
        (make_key(is_revoked=True), 401, "revoked"),
    ],
    ids=["legacy", "no-capability", "other-project", "read-grant", "paused-grant", "retention", "revoked"],
)
def test_a_key_that_may_not_open_it_is_refused(world: World, key, status, says) -> None:
    world.change(key=key)
    response = mint(client(world))
    assert response.status_code == status, response.text
    assert says in response.text
    assert all(r["result"] == "failure" for r in world.actions(MINT))


def test_another_projects_instance_is_refused_even_with_its_name(world: World) -> None:
    response = mint(client(world), instance="other-1")
    assert response.status_code == 404, "the key's project holds no such instance"
    other = client(world).post("/api/v1/integrations/console-tickets", json={**body("other-1"), "project": "tenant-b"},
                               headers=HEADERS)
    assert other.status_code == 403


def test_another_cluster_is_refused(world: World) -> None:
    response = client(world).post("/api/v1/integrations/console-tickets", json={**body(), "cluster_id": "lab-2"},
                                  headers=HEADERS)
    assert response.status_code == 403


@pytest.mark.parametrize(
    "setup, status, code",
    [
        (lambda w: w.instances.pop((PROJECT, CONTAINER)), 404, "instance_not_found"),
        (lambda w: w.instances.update({(PROJECT, CONTAINER): ("container", STOPPED)}), 409, "instance_not_running"),
        (lambda w: w.fenced.add(CONTAINER), 409, "migration"),
        (lambda w: setattr(w, "read_only", True), 403, "read-only"),
    ],
    ids=["missing", "stopped", "fenced", "read-only-mode"],
)
def test_an_instance_that_cannot_open_now_is_refused(world: World, setup, status, code) -> None:
    setup(world)
    response = mint(client(world))
    assert response.status_code == status and code in response.text.lower()


def test_without_a_dashboard_address_no_link_is_made(world: World, monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "public_dashboard_url", "")
    response = mint(client(world))
    assert response.status_code == 503 and _code(response) == "console_links_not_configured"


@pytest.mark.parametrize(
    "change",
    [
        {"subject": {}},
        {"subject": {"external_id": "", "email": None}},
        {"subject": {"email": "not-an-address"}},
        {"subject": {"external_id": "line\nbreak"}},
        {"instance": "../web-1"},
        {"project": "a/b"},
        {"kind": "files"},
        {"console_type": "vga"},
        {"session_minutes": 0},
        {"extra": True},
    ],
)
def test_a_malformed_request_is_refused_before_anything_runs(world: World, change) -> None:
    response = client(world).post("/api/v1/integrations/console-tickets", json={**body(), **change}, headers=HEADERS)
    assert response.status_code == 422, (change, response.text)
    assert world.audit == []


def test_a_shorter_session_is_kept_and_a_longer_one_capped(world: World) -> None:
    assert mint(client(world), session_minutes=30).json()["session_max_seconds"] == 1800
    assert mint(client(world), session_minutes=1440).json()["session_max_seconds"] == 240 * 60


def test_links_past_the_minute_budget_wait(world: World) -> None:
    console_launch.set_stores(
        WsTicketStore(mac_key=b"k", ticket_prefix="orcastra:console_launch", budget=2), console_launch.get_session_store()
    )
    http = client(world)
    assert [mint(http).status_code for _ in range(3)] == [201, 201, 429]
    assert mint(http).headers.get("retry-after") == "60"


def test_a_store_outage_is_a_503(world: World, monkeypatch) -> None:
    async def down(_grant):
        raise TicketStoreUnavailable("down")

    monkeypatch.setattr(console_launch, "mint_launch", down)
    assert mint(client(world)).status_code == 503


# ── the customer's page ──────────────────────────────────────────────────────────────────────────

def test_a_link_opens_one_session_once(world: World) -> None:
    http = client(world)
    token = token_of(mint(http).json()["launch_url"])

    first = http.post("/api/v1/console-launch/redeem", json={"token": token})
    again = http.post("/api/v1/console-launch/redeem", json={"token": token})

    assert first.status_code == 201 and first.headers["cache-control"] == "no-store"
    session = first.json()
    assert (session["instance"], session["kind"], session["project"]) == (CONTAINER, "terminal", PROJECT)
    assert 240 * 60 - 5 < session["expires_at"] - time.time() <= 240 * 60
    assert again.status_code == 401 and _code(again) == "link_invalid"
    assert [r["result"] for r in world.actions(LAUNCH)] == ["success"]


def test_an_old_link_has_expired(world: World, monkeypatch) -> None:
    http = client(world)
    token = token_of(mint(http).json()["launch_url"])
    later = time.time() + 120
    monkeypatch.setattr(console_launch, "time", SimpleNamespace(time=lambda: later))
    response = http.post("/api/v1/console-launch/redeem", json={"token": token})
    assert response.status_code == 401 and _code(response) == "link_invalid"


@pytest.mark.parametrize("token", ["x" * 43, "not a token at all but long enough", "A" * 128])
def test_an_unknown_link_opens_nothing(world: World, token) -> None:
    response = client(world).post("/api/v1/console-launch/redeem", json={"token": token})
    assert response.status_code == 401 and _code(response) == "link_invalid"


@pytest.mark.parametrize("payload", [{}, {"token": "short"}, {"token": "x" * 200}, {"token": "x" * 43, "extra": 1}])
def test_a_malformed_redeem_is_refused(world: World, payload) -> None:
    assert client(world).post("/api/v1/console-launch/redeem", json=payload).status_code == 422


@pytest.mark.parametrize(
    "edit",
    [
        lambda w: w.change(key=make_key(is_revoked=True)),
        lambda w: w.change(key=make_key(is_active=False)),
        lambda w: w.change(key=None),
        lambda w: w.change(key=make_key(capabilities=("inventory.read",))),
        lambda w: w.change(key=make_key(projects=("tenant-b",))),
        lambda w: w.rotate(),
    ],
    ids=["revoked", "deactivated", "deleted", "capability-withdrawn", "project-removed", "secret-rotated"],
)
def test_a_link_dies_with_the_keys_access(world: World, edit) -> None:
    http = client(world)
    token = token_of(mint(http).json()["launch_url"])
    edit(world)
    response = http.post("/api/v1/console-launch/redeem", json={"token": token})
    assert response.status_code == 403 and _code(response) == "access_ended"
    assert "revoked" not in response.text and "rotated" not in response.text, "the customer is not told the key's internals"
    assert [r["result"] for r in world.actions(LAUNCH)] == ["failure"]


def test_a_move_that_started_after_the_link_refuses_it(world: World) -> None:
    http = client(world)
    token = token_of(mint(http).json()["launch_url"])
    world.fenced.add(CONTAINER)
    response = http.post("/api/v1/console-launch/redeem", json={"token": token})
    assert response.status_code == 409 and _code(response) == "migration_in_progress"


# ── socket tickets ───────────────────────────────────────────────────────────────────────────────

def test_a_session_mints_tickets_for_its_one_instance(world: World) -> None:
    http = client(world)
    session = open_session(http)
    response = http.post("/api/v1/console-launch/tickets", json={"session": session["session"]})

    assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
    data = response.json()
    assert data["tickets"] is None
    claims = _claims(data["ticket"])
    assert claims.kind == "terminal"
    assert claims.target == WsTarget(host=CLUSTER, project=PROJECT, instance=CONTAINER)
    assert claims.email is None and claims.groups == () and claims.roles == ()
    assert claims.principal["key_id"] == "oak_console" and claims.principal["type"] == "integration_key"
    assert claims.principal["subject"] == {"external_id": "whmcs-client-42", "email": "customer@example.test"}
    assert abs(claims.session_exp - session["expires_at"]) < 1


def test_a_display_gets_one_ticket_per_channel_in_one_group(world: World) -> None:
    http = client(world)
    session = open_session(http, instance=VM, kind="console")
    data = http.post("/api/v1/console-launch/tickets", json={"session": session["session"]}).json()

    assert len(data["tickets"]) == 4 and data["ticket"] == data["tickets"][0]
    claims = [_claims(t) for t in data["tickets"]]
    assert len({c.group for c in claims}) == 1 and claims[0].group
    assert all(c.target == WsTarget(host=CLUSTER, project=PROJECT, instance=VM, console_type="vga") for c in claims)


def test_an_ended_or_unknown_session_mints_nothing(world: World, monkeypatch) -> None:
    http = client(world)
    session = open_session(http)
    unknown = http.post("/api/v1/console-launch/tickets", json={"session": "y" * 43})
    later = time.time() + 240 * 60 + 1
    monkeypatch.setattr(console_launch, "time", SimpleNamespace(time=lambda: later))
    ended = http.post("/api/v1/console-launch/tickets", json={"session": session["session"]})
    assert unknown.status_code == 401 and _code(unknown) == "session_ended"
    assert ended.status_code == 401 and _code(ended) == "session_ended"


def test_a_session_mints_nothing_once_the_key_is_revoked(world: World) -> None:
    http = client(world)
    session = open_session(http)
    world.change(key=make_key(is_revoked=True))
    response = http.post("/api/v1/console-launch/tickets", json={"session": session["session"]})
    assert response.status_code == 403 and _code(response) == "access_ended"


def test_a_vault_outage_is_a_503_not_a_refusal(world: World) -> None:
    http = client(world)
    session = open_session(http)
    world.change(vault_down=True)
    response = http.post("/api/v1/console-launch/tickets", json={"session": session["session"]})
    assert response.status_code == 503 and _code(response) == "unavailable"


def test_the_launch_token_cannot_be_used_as_a_session(world: World) -> None:
    http = client(world)
    token = token_of(mint(http).json()["launch_url"])
    response = http.post("/api/v1/console-launch/tickets", json={"session": token})
    assert response.status_code == 401, "the two stores sign with their own keys and prefixes"
    assert http.post("/api/v1/console-launch/redeem", json={"token": token}).status_code == 201


def test_the_dashboard_address_is_the_configured_one(world: World) -> None:
    assert mint(client(world)).json()["launch_url"].startswith(DASHBOARD + "/console-launch#")
