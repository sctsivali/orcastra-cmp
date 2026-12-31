"""A caller cannot choose the address its rate limits and audit rows are keyed by.

Two holes, both behind a proxy the backend trusts by network range:
- `x-orcastra-client-ip` is the frontend proxy's own header, but it was believed from any trusted
  address. A Cloudflare tunnel connector or a LAN host on a private range passes a client's copy of
  it straight through. It is now believed only from the frontend container itself.
- `X-Forwarded-For` was read from the left, where the client writes. Each proxy appends what it saw,
  so the client is the rightmost entry no trusted proxy wrote.
"""

import pytest
from starlette.requests import Request

from app.core import request_security as rs


def _request(peer: str, headers: dict) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/x",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": (peer, 40000),
        "query_string": b"",
    }
    return Request(scope)


def _resolve(peer: str, headers: dict):
    # The documentation ranges these tests use are not global addresses, so private forwarded
    # addresses are allowed; the trusted ranges are still the default private ones.
    return rs.resolve_client_ip(_request(peer, headers), allow_private_forwarded_ips=True)


@pytest.fixture(autouse=True)
def frontend_at_10(monkeypatch):
    rs.set_frontend_peers({"10.0.0.4"})
    yield
    rs.set_frontend_peers(None)


def test_the_frontend_header_from_the_frontend_is_believed():
    out = _resolve("10.0.0.4", {"x-orcastra-client-ip": "203.0.113.9"})
    assert (out.client_ip, out.source, out.from_frontend) == ("203.0.113.9", "x-orcastra-client-ip", True)


def test_the_frontend_header_from_any_other_trusted_peer_is_ignored():
    headers = {"x-orcastra-client-ip": "198.51.100.66", "cf-connecting-ip": "203.0.113.9"}
    out = _resolve("10.0.0.7", headers)
    assert (out.client_ip, out.source, out.from_frontend) == ("203.0.113.9", "cf-connecting-ip", False)


def test_a_client_copy_of_the_frontend_header_alone_changes_nothing():
    out = _resolve("10.0.0.7", {"x-orcastra-client-ip": "198.51.100.66"})
    assert out.client_ip == "10.0.0.7"


def test_on_one_host_the_frontend_is_the_loopback_address_that_was_named():
    """nginx and the frontend both come over loopback there, each from an address of its own."""
    rs.set_frontend_peers({"127.0.0.1"})
    assert rs.is_frontend_peer("127.0.0.1")
    assert not rs.is_frontend_peer("127.0.0.2") and not rs.is_frontend_peer("::1")
    out = _resolve("127.0.0.2", {"x-orcastra-client-ip": "198.51.100.66", "x-real-ip": "203.0.113.9"})
    assert (out.client_ip, out.source, out.from_frontend) == ("203.0.113.9", "x-real-ip", False)


def test_in_a_container_of_its_own_loopback_stays_the_backend_itself():
    assert rs.is_frontend_peer("127.0.0.1") and rs.is_frontend_peer("::1")


def test_without_a_known_frontend_the_header_keeps_its_old_trust(monkeypatch):
    # A deployment where the frontend name does not resolve (outside Docker) keeps working, with
    # the startup warning saying why.
    rs.set_frontend_peers(None)
    out = _resolve("10.0.0.7", {"x-orcastra-client-ip": "203.0.113.9"})
    assert out.client_ip == "203.0.113.9"


@pytest.mark.parametrize(
    "xff,expected",
    [
        ("198.51.100.66, 203.0.113.9", "203.0.113.9"),
        ("198.51.100.66, 203.0.113.9, 10.0.0.8", "203.0.113.9"),
        ("203.0.113.9", "203.0.113.9"),
        ("198.51.100.66, garbage", "10.0.0.7"),
    ],
)
def test_forwarded_for_is_read_from_the_right(xff, expected):
    out = _resolve("10.0.0.7", {"x-forwarded-for": xff})
    assert out.client_ip == expected


def test_a_chain_of_private_hops_names_the_leftmost_when_private_clients_are_allowed():
    out = rs.resolve_client_ip(
        _request("10.0.0.7", {"x-forwarded-for": "192.168.1.5, 10.0.0.8"}), allow_private_forwarded_ips=True
    )
    assert out.client_ip == "192.168.1.5"


def test_an_untrusted_peer_is_its_own_address_whatever_it_sends():
    out = rs.resolve_client_ip(
        _request("203.0.113.50", {"x-orcastra-client-ip": "1.1.1.1", "x-forwarded-for": "1.1.1.1"})
    )
    assert (out.client_ip, out.trusted_proxy) == ("203.0.113.50", False)


def test_frontend_peers_are_read_from_names_and_addresses(monkeypatch):
    import socket

    monkeypatch.setattr(
        rs.socket, "getaddrinfo",
        lambda host, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.9", 0))]
        if host == "frontend" else (_ for _ in ()).throw(socket.gaierror("no such name")),
    )
    rs.refresh_frontend_peers("frontend, 10.0.0.3, missing-name")
    assert _resolve("10.0.0.9", {"x-orcastra-client-ip": "203.0.113.9"}).from_frontend
    assert _resolve("10.0.0.3", {"x-orcastra-client-ip": "203.0.113.9"}).from_frontend


def test_no_resolvable_frontend_leaves_the_set_unknown(monkeypatch):
    import socket

    monkeypatch.setattr(rs.socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(socket.gaierror("x")))
    rs.set_frontend_peers(None)
    rs.refresh_frontend_peers("frontend")
    assert rs.frontend_peers_known() is False


def test_a_failed_refresh_keeps_the_last_answer(monkeypatch):
    import socket

    monkeypatch.setattr(rs.socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(socket.gaierror("x")))
    rs.refresh_frontend_peers("frontend")
    assert rs.is_frontend_peer("10.0.0.4") and not rs.is_frontend_peer("10.0.0.7")


def test_an_unresolved_frontend_is_reported_once_and_only_after_a_while(monkeypatch, caplog):
    import asyncio
    import logging

    rs.set_frontend_peers(None)
    monkeypatch.setattr(rs, "refresh_frontend_peers", lambda hosts: None)
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 12:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    with caplog.at_level(logging.WARNING, logger=rs.__name__):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(rs.keep_frontend_peers_fresh("frontend", interval=10.0, warn_after=60.0))
    warnings = [r for r in caplog.records if "has not resolved" in r.getMessage()]
    assert len(warnings) == 1
