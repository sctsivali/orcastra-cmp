# ruff: noqa: F811 - `world` is the shared fixture, imported by name and taken as a parameter
"""A console link ends for good when the key loses it, opens only the instance it was minted for,
and cannot be starved or spoofed by someone without one.

- An instance replaced under the same name opens nothing from an older link.
- A refusal (the key revoked, its capability or grant withdrawn) ends the session: giving the key
  its access back does not revive a link already handed out.
- Junk tokens are budgeted on their own, so they never spend the budget valid links need, even
  when every customer reaches the backend from the frontend container's one address.
- Refused attempts reach the activity log with the key's own reason; the customer only ever reads
  the plain sentence.
- The subject cannot carry invisible or reordering characters, and a link to a public address is https.
"""

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from starlette.requests import Request

from app.core import console_launch, ws_close
from app.core.config import get_settings
from app.core.console_launch import KeyConsolePrincipal
from app.middleware import security
from app.routers import console_launch as launch_router
from app.routers.console_launch import ACCESS_ENDED, AUDIT_LAUNCH
from app.routers.integrations_console import AUDIT_MINT
from app.services import key_console_socket
from tests._console_link_world import (
    CLUSTER, CONTAINER, HEADERS, PROJECT, World, body, client, make_key, mint, open_session, token_of,
    world,  # noqa: F401 - the fixture
)
from tests.test_a_console_link_socket_follows_its_key import Socket, _principal


def _admit(principal: KeyConsolePrincipal) -> Socket:
    socket = Socket({}, CONTAINER)
    asyncio.run(key_console_socket.admit(socket, principal, label="terminal"))
    return socket


def _session_alive(principal: KeyConsolePrincipal) -> bool:
    return asyncio.run(console_launch.read_session_digest(principal.session_digest)) is not None


# ── the instance, not only its name ───────────────────────────────────────────────────────────────

def test_a_link_opens_nothing_once_another_instance_has_its_name(world: World) -> None:
    principal = _principal(world)
    world.uuids[(PROJECT, CONTAINER)] = "uuid-of-a-new-instance"

    assert _admit(principal).closed == [(ws_close.FORBIDDEN, "forbidden")]
    assert not _session_alive(principal)


def test_a_link_to_a_deleted_instance_ends(world: World) -> None:
    principal = _principal(world)
    del world.instances[(PROJECT, CONTAINER)]

    assert _admit(principal).closed == [(ws_close.FORBIDDEN, "forbidden")]
    assert not _session_alive(principal)


def test_an_unreachable_cluster_keeps_the_session_for_a_reconnect(world: World, monkeypatch) -> None:
    from fastapi import HTTPException

    from app.services import key_console_instance

    principal = _principal(world)

    async def unreachable(*_: Any) -> Any:
        raise HTTPException(status_code=503, detail={"code": "cluster_unreachable", "message": "down"})

    monkeypatch.setattr(key_console_instance, "instance_facts", unreachable)
    assert _admit(principal).closed == [(ws_close.SERVER, "upstream_unavailable")]
    assert _session_alive(principal)


def test_a_server_that_reports_no_uuid_still_opens_the_console(world: World) -> None:
    world.uuids[(PROJECT, CONTAINER)] = None
    principal = _principal(world)

    assert _admit(principal).closed == []


# ── ended for good ────────────────────────────────────────────────────────────────────────────────

def test_a_socket_refusal_ends_the_session_even_if_access_comes_back(world: World) -> None:
    principal = _principal(world)
    world.change(key=make_key(capabilities=("inventory.read",)))
    assert _admit(principal).closed == [(ws_close.FORBIDDEN, "forbidden")]

    world.change(key=make_key())
    assert _admit(principal).closed == [(ws_close.AUTH, "session_ended")]


def test_a_ticket_refusal_ends_the_session_and_is_recorded_with_its_reason(world: World) -> None:
    http = client(world)
    session = open_session(http)["session"]
    world.change(key=make_key(capabilities=("inventory.read",)))

    refused = http.post("/api/v1/console-launch/tickets", json={"session": session})
    assert refused.status_code == 403
    assert refused.json()["detail"] == {"code": "access_ended", "message": ACCESS_ENDED}
    [record] = [r for r in world.actions(AUDIT_LAUNCH) if r["result"] == "failure"]
    assert record["details"]["step"] == "tickets"
    assert "console.open" in record["error_message"]

    world.change(key=make_key())
    again = http.post("/api/v1/console-launch/tickets", json={"session": session})
    assert again.status_code == 401 and again.json()["detail"]["code"] == "session_ended"


def test_no_answer_on_the_customer_path_may_be_cached(world: World) -> None:
    http = client(world)
    minted = mint(http)
    token = token_of(minted.json()["launch_url"])
    session = http.post("/api/v1/console-launch/redeem", json={"token": token})
    answers = {
        "link": minted,
        "session": session,
        "tickets": http.post("/api/v1/console-launch/tickets", json={"session": session.json()["session"]}),
        "spent link": http.post("/api/v1/console-launch/redeem", json={"token": token}),
        "unknown session": http.post("/api/v1/console-launch/tickets", json={"session": "x" * 43}),
    }
    world.change(key=make_key(capabilities=("inventory.read",)))
    answers["access ended"] = http.post("/api/v1/console-launch/tickets", json={"session": session.json()["session"]})
    world.change(vault_down=True)
    answers["outage"] = http.post("/api/v1/console-launch/redeem", json={"token": token_of(mint_ok(world))})
    assert {name: r.status_code for name, r in answers.items()} == {
        "link": 201, "session": 201, "tickets": 201, "spent link": 401, "unknown session": 401,
        "access ended": 403, "outage": 503,
    }
    assert {name: r.headers.get("cache-control") for name, r in answers.items()} == dict.fromkeys(answers, "no-store")


def mint_ok(world: World) -> str:
    """A link minted while the key store still answers, for a redeem during the outage."""
    world.change(vault_down=False, key=make_key())
    minted = mint(client(world))
    world.change(vault_down=True)
    return minted.json()["launch_url"]


def test_an_outage_at_the_ticket_step_keeps_the_session(world: World) -> None:
    http = client(world)
    session = open_session(http)["session"]
    world.change(vault_down=True)
    assert http.post("/api/v1/console-launch/tickets", json={"session": session}).status_code == 503

    world.change(vault_down=False)
    assert http.post("/api/v1/console-launch/tickets", json={"session": session}).status_code == 201


def test_a_refused_redeem_records_the_keys_reason_not_the_customer_sentence(world: World) -> None:
    http = client(world)
    token = token_of(mint(http).json()["launch_url"])
    world.change(key=make_key(projects=("tenant-b",)))

    refused = http.post("/api/v1/console-launch/redeem", json={"token": token})
    assert refused.status_code == 403 and refused.json()["detail"]["message"] == ACCESS_ENDED
    [record] = [r for r in world.actions(AUDIT_LAUNCH) if r["result"] == "failure"]
    assert record["error_message"] != ACCESS_ENDED and PROJECT in record["error_message"]


# ── budgets ───────────────────────────────────────────────────────────────────────────────────────

def _request(path: str) -> Request:
    return Request({"type": "http", "method": "POST", "path": path, "headers": [], "client": ("10.0.0.9", 1234),
                    "query_string": b""})


def _resolution(source: str, *, from_frontend: bool = True, trusted: bool = True) -> Any:
    return SimpleNamespace(client_ip="10.0.0.9", direct_ip="10.0.0.9", source=source,
                           trusted_proxy=trusted, from_frontend=from_frontend)


@pytest.mark.parametrize(
    "path, resolution, shared",
    [
        ("/api/v1/console-launch/redeem", _resolution("direct"), False),
        ("/api/v1/console-launch/tickets", _resolution("direct"), False),
        # The customer's own address was forwarded: their own bucket, as for anyone.
        ("/api/v1/console-launch/redeem", _resolution("x-orcastra-client-ip"), True),
        # Not from this deployment's frontend: an address like any other.
        ("/api/v1/console-launch/redeem", _resolution("direct", from_frontend=False), True),
        ("/api/v1/console-launch/redeem", _resolution("direct", trusted=False), True),
        ("/api/v1/console-launch/redeem/extra", _resolution("direct"), True),
        ("/api/v1/clusters", _resolution("direct"), True),
    ],
    ids=["redeem", "tickets", "forwarded", "not-frontend", "untrusted-peer", "other-subpath", "other-route"],
)
def test_only_unattributed_console_link_calls_leave_the_shared_address_bucket(monkeypatch, path, resolution, shared):
    monkeypatch.setattr(security, "resolve_client_ip", lambda *_a, **_k: resolution)
    middleware = security.RequestSecurityMiddleware(lambda *_: None, get_settings())
    keys = [key for key, _limit in middleware._rate_limit_keys("10.0.0.9", _request(path))]
    assert any(key.startswith("ip:") for key in keys) is shared


def test_junk_tokens_run_out_of_budget_without_touching_a_valid_link(world: World, monkeypatch) -> None:
    http = client(world)
    token = token_of(mint(http).json()["launch_url"])
    counted: List[str] = []

    def spent(client_ip: str) -> int:
        counted.append(client_ip)
        return 42

    monkeypatch.setattr(launch_router, "count_console_link_miss", spent)
    junk = http.post("/api/v1/console-launch/redeem", json={"token": "j" * 43})
    assert junk.status_code == 429 and junk.headers["Retry-After"] == "42"
    assert junk.json()["detail"]["code"] == "too_many_connections"
    junk_session = http.post("/api/v1/console-launch/tickets", json={"session": "j" * 43})
    assert junk_session.status_code == 429

    redeemed = http.post("/api/v1/console-launch/redeem", json={"token": token})
    assert redeemed.status_code == 201
    assert http.post("/api/v1/console-launch/tickets", json={"session": redeemed.json()["session"]}).status_code == 201
    assert len(counted) == 2


def test_a_miss_under_budget_still_says_the_link_is_used(world: World, monkeypatch) -> None:
    monkeypatch.setattr(launch_router, "count_console_link_miss", lambda _ip: None)
    refused = client(world).post("/api/v1/console-launch/redeem", json={"token": "j" * 43})
    assert refused.status_code == 401 and refused.json()["detail"]["code"] == "link_invalid"


@pytest.mark.parametrize("allowed, expected", [(True, None), (None, None), (False, 17)],
                         ids=["under", "redis-down-fails-open", "over"])
def test_the_miss_budget_is_one_shared_counter_per_address(monkeypatch, allowed, expected) -> None:
    calls: List[str] = []

    def shared(key: str, limit: int, window: int) -> Any:
        calls.append(key)
        return allowed

    monkeypatch.setattr(security, "_shared_allow", shared)
    monkeypatch.setattr(security, "_shared_retry_after", lambda _key, _window: 17)
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    assert security.count_console_link_miss("198.51.100.4") == expected
    assert calls == ["console-link-miss:198.51.100.4"]


# ── the audit trail ───────────────────────────────────────────────────────────────────────────────

def test_a_key_without_console_open_is_recorded_where_it_pointed(world: World) -> None:
    world.change(key=make_key(capabilities=("inventory.read",)))
    refused = mint(client(world))
    assert refused.status_code == 403 and "console.open" in str(refused.json()["detail"])

    [record] = world.actions(AUDIT_MINT)
    assert record["result"] == "failure" and "console.open" in record["error_message"]
    assert (record["cluster_id"], record["project"], record["target_id"]) == (CLUSTER, PROJECT, CONTAINER)
    assert record["target_organization_id"] == 7


def test_a_refused_capability_with_a_body_that_is_not_json_is_still_refused(world: World) -> None:
    world.change(key=make_key(capabilities=("inventory.read",)))
    refused = client(world).post(
        "/api/v1/integrations/console-tickets", content=b"not json",
        headers={**HEADERS, "Content-Type": "application/json"},
    )
    assert refused.status_code in (403, 422)


def test_every_mint_names_the_tenant_it_reached(world: World) -> None:
    http = client(world)
    assert mint(http).status_code == 201
    world.instances[(PROJECT, CONTAINER)] = ("container", (102, "Stopped"))
    assert mint(http).status_code == 409
    assert [r["target_organization_id"] for r in world.actions(AUDIT_MINT)] == [7, 7]


# ── what a key may write and where links point ───────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["client\u202e42", "client\u200b42", "client\u008542", "client\u202842"],
                         ids=["bidi-override", "zero-width", "c1-control", "line-separator"])
@pytest.mark.parametrize("field", ["external_id", "email"])
def test_a_subject_cannot_hide_or_reorder_what_operators_read(world: World, field: str, value: str) -> None:
    subject: Dict[str, Any] = {"external_id": "whmcs-1", "email": "customer@example.test"}
    subject[field] = value if field == "external_id" else value + "@example.test"
    refused = client(world).post(
        "/api/v1/integrations/console-tickets", json=body(subject=subject), headers=HEADERS,
    )
    assert refused.status_code == 422


def test_a_subject_in_any_script_is_kept(world: World) -> None:
    subject = {"external_id": "клиент-42", "email": "pelanggan@contoh.test"}
    assert client(world).post(
        "/api/v1/integrations/console-tickets", json=body(subject=subject), headers=HEADERS,
    ).status_code == 201


def test_a_public_address_is_not_accepted_over_plain_http() -> None:
    import ipaddress

    from app.routers.integrations_console import _not_public

    def host_in(network: str) -> str:
        return str(ipaddress.ip_network(network)[1])

    # A tailnet (shared address space), a LAN, link-local: reached only from this network.
    assert _not_public(host_in("100.64.0.0/10")) and _not_public("fd00::1") and _not_public(host_in("169.254.0.0/16"))
    assert not _not_public("1.1.1.1") and not _not_public("2606:4700::1111")
    assert not _not_public("dashboard.example.test") and not _not_public(None)


@pytest.mark.parametrize(
    "url, debug, status",
    [
        ("http://dashboard.example.test", False, 503),
        ("http://dashboard.example.test", True, 201),
        ("http://localhost:3000", False, 201),
        ("http://127.0.0.1:3000", False, 201),
        ("http://10.0.0.5:4321", False, 201),
        ("https://dashboard.example.test", False, 201),
    ],
    ids=["plain-http-name", "plain-http-debug", "localhost", "loopback", "lan", "https"],
)
def test_links_point_at_https_unless_only_this_network_reaches_them(
    world: World, monkeypatch, url, debug, status,
) -> None:
    monkeypatch.setattr(get_settings(), "public_dashboard_url", url)
    monkeypatch.setattr(get_settings(), "debug", debug)
    answered = mint(client(world))
    assert answered.status_code == status
    if status == 503:
        assert answered.json()["detail"]["code"] == "console_links_not_configured"
