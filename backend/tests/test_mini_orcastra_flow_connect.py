"""Mini connects to Orcastra Flow with OAuth code + PKCE, keeps the agent's credentials private,
and never enrolls the first Administrator through the tunnel."""

from __future__ import annotations

import base64
import hashlib
import os
import stat
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from app.editions.mini import flow_connect as fc

DASHBOARD = "https://192.168.1.20:6969"
FLOW = "https://flow.orcastra.io"


def _grant(**over):
    grant = {
        "slug": "kantor-jkt",
        "instance_id": "inst_0001",
        "agent_token": "t" * 48,
        "public_host": "kantor-jkt.flow.orcastra.io",
        "gateway": {"server_addr": "gw.flow.orcastra.io", "server_port": 7000},
        "update_signing_key": "-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEA" + "A" * 43 + "=\n-----END PUBLIC KEY-----",
    }
    grant.update(over)
    return grant


def _start(tmp_path, who="admin@mini.local", now=1000.0):
    url = fc.start(state_dir=str(tmp_path), flow_url=FLOW, client_id="orcastra-mini", dashboard_url=DASHBOARD,
                   started_by=who, instance_name="Kantor", now=now)
    return url, {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}


def test_start_sends_an_s256_challenge_and_keeps_only_the_verifier(tmp_path) -> None:
    url, q = _start(tmp_path)
    assert url.startswith(f"{FLOW}/connect/authorize?")
    assert q["code_challenge_method"] == "S256"
    assert q["redirect_uri"] == f"{DASHBOARD}/orcastra-flow/callback"
    pending = fc._read_json(str(tmp_path), fc.PENDING)
    expected = base64.urlsafe_b64encode(hashlib.sha256(pending["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert q["code_challenge"] == expected
    assert q["state"] not in str(pending), "the state itself is never stored, only its hash"
    assert stat.S_IMODE(os.stat(tmp_path / fc.PENDING).st_mode) == 0o600


@pytest.mark.parametrize("url", ["http://flow.orcastra.io", "https://flow.orcastra.io/x", "https://u:p@flow.orcastra.io", ""])
def test_flow_url_must_be_a_bare_https_origin(url) -> None:
    with pytest.raises(fc.FlowConnectError):
        fc.flow_base(url)


def test_a_state_is_redeemed_once_by_the_admin_who_started(tmp_path) -> None:
    _, q = _start(tmp_path)
    with pytest.raises(fc.FlowConnectError) as other:
        fc.take_pending(state_dir=str(tmp_path), state=q["state"], caller="someone@else", now=1001)
    assert other.value.code == "other_admin"
    # The pending flow is gone after any matching attempt: a code cannot be replayed.
    with pytest.raises(fc.FlowConnectError) as again:
        fc.take_pending(state_dir=str(tmp_path), state=q["state"], caller="admin@mini.local", now=1001)
    assert again.value.code == "no_pending"


def test_wrong_and_expired_states_are_refused(tmp_path) -> None:
    _, q = _start(tmp_path)
    with pytest.raises(fc.FlowConnectError) as wrong:
        fc.take_pending(state_dir=str(tmp_path), state="x" * 43, caller="admin@mini.local", now=1001)
    assert wrong.value.code == "state_mismatch"
    with pytest.raises(fc.FlowConnectError) as late:
        fc.take_pending(state_dir=str(tmp_path), state=q["state"], caller="admin@mini.local",
                        now=1000 + fc.PENDING_TTL_SECONDS + 1)
    assert late.value.code == "expired"


def test_a_valid_grant_writes_private_files_for_the_agent(tmp_path) -> None:
    grant = fc.validate_grant(_grant(), "flow.orcastra.io")
    connection = fc.store_connection(state_dir=str(tmp_path), flow_url=FLOW, grant=grant, connected_by="a@b", now=5)
    assert connection["public_url"] == "https://kantor-jkt.flow.orcastra.io"
    assert "agent_token" not in connection
    agent = fc._read_json(str(tmp_path), fc.AGENT)
    assert agent["local_service"] == "nginx:8443" and agent["proxy_protocol"] == "v2"
    for name in (fc.AGENT, fc.CONNECTION, fc.SIGNING_KEY):
        assert stat.S_IMODE(os.stat(tmp_path / name).st_mode) == 0o600, name
    assert fc.is_connected(str(tmp_path))
    status = fc.status(str(tmp_path), FLOW)
    assert status["connected"] and status["tunnel"] == "unknown" and "agent_token" not in status
    fc.forget_connection(str(tmp_path))
    assert not fc.is_connected(str(tmp_path))


def test_connecting_twice_is_refused(tmp_path) -> None:
    fc.store_connection(state_dir=str(tmp_path), flow_url=FLOW, grant=fc.validate_grant(_grant(), "flow.orcastra.io"),
                        connected_by="a@b")
    with pytest.raises(fc.FlowConnectError) as twice:
        _start(tmp_path)
    assert twice.value.code == "already_connected"


@pytest.mark.parametrize("over", [
    {"public_host": "kantor-jkt.evil.example"},           # outside the gateway domain
    {"public_host": "other.flow.orcastra.io"},            # not this slug
    {"slug": "Bad_Slug"},
    {"agent_token": "short"},
    {"gateway": {"server_addr": "gw.evil.example", "server_port": 7000}},
    {"gateway": {"server_addr": "gw.flow.orcastra.io", "server_port": 0}},
    {"update_signing_key": "not a key"},
])
def test_a_grant_outside_the_contract_is_refused(over) -> None:
    with pytest.raises(fc.FlowConnectError) as refused:
        fc.validate_grant(_grant(**over), "flow.orcastra.io")
    assert refused.value.status == 502


def _request(via=None):
    headers = {} if via is None else {"x-orcastra-via": via}
    return SimpleNamespace(headers=headers)


def test_enrollment_through_the_tunnel_is_always_refused(tmp_path, monkeypatch) -> None:
    from app.editions.mini.routers import orcastra_flow

    monkeypatch.setattr(orcastra_flow, "mini_settings", lambda: SimpleNamespace(flow_state_dir=str(tmp_path)))
    assert orcastra_flow.bootstrap_refusal(_request("flow"))
    assert orcastra_flow.bootstrap_refusal(_request("lan")) is None
    assert orcastra_flow.bootstrap_refusal(_request()) is None  # not connected: unchanged behaviour

    fc.store_connection(state_dir=str(tmp_path), flow_url=FLOW, grant=fc.validate_grant(_grant(), "flow.orcastra.io"),
                        connected_by="a@b")
    assert orcastra_flow.bootstrap_refusal(_request("lan")) is None
    assert orcastra_flow.bootstrap_refusal(_request()), "connected: only a request nginx marked lan enrolls"
    assert orcastra_flow.bootstrap_refusal(_request("flow"))
