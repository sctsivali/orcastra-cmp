"""The one-command install, Vault auto-unseal, the Orcastra Flow agent, the host updater and the
tunnel's nginx listener: the deployment pieces of the Orcastra Flow connection."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.mini.yml").read_text())["services"]
CONF = (ROOT / "mini" / "nginx" / "mini.conf").read_text()


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


install = _load("mini_install", ROOT / "mini" / "install.py")
updater = _load("mini_updater", ROOT / "mini" / "updater" / "orcastra-mini-updater.py")
TEMPLATE = (ROOT / ".env.mini.example").read_text()


# -- install: the env file ---------------------------------------------------------------------

def _env(existing=None, **kw):
    counter = iter(range(10_000))
    kw.setdefault("host", "192.168.1.20")
    kw.setdefault("port", 6969)
    return install.parse_env(install.render_env(TEMPLATE, existing or {}, token=lambda: f"s{next(counter):031d}", **kw))


def test_every_secret_is_generated_and_distinct() -> None:
    env = _env()
    for key in install.SECRETS:
        assert len(env[key]) >= 32, key
    assert env["LOCAL_JWT_SECRET"] != env["SECRET_KEY"]
    assert env["DATABASE_URL"] == f"postgresql+asyncpg://orcastra:{env['POSTGRES_PASSWORD']}@postgres:5432/orcastra"
    assert env["NEXTAUTH_URL"] == env["NEXT_PUBLIC_API_URL"] == env["CORS_ORIGINS"] == "https://192.168.1.20:6969"


def test_a_rerun_keeps_secrets_and_follows_the_new_address() -> None:
    first = _env()
    second = _env(first, host="mini.lan", port=7443, flow=True)
    for key in install.SECRETS:
        assert second[key] == first[key], key
    assert second["NEXTAUTH_URL"] == "https://mini.lan:7443"
    assert second["COMPOSE_PROFILES"] == "flow"
    assert _env(second, auto_unseal=True)["COMPOSE_PROFILES"] == "auto-unseal"


def test_the_env_file_has_no_unfilled_required_value() -> None:
    env = _env()
    for key in ("POSTGRES_PASSWORD", "SECRET_KEY", "LOCAL_JWT_SECRET", "NEXTAUTH_SECRET", "AUTH_PROXY_SECRET"):
        assert env.get(key), key
    assert env["FLOW_URL"] == "https://flow.orcastra.io"


@pytest.mark.parametrize("host", ["bad host", "-x.lan", "a..b", "x" * 300])
def test_a_bad_host_is_refused(host) -> None:
    with pytest.raises(install.InstallError):
        install.check_host(host)


def test_ipv6_hosts_are_bracketed() -> None:
    assert _env(host="fd00::5")["NEXTAUTH_URL"] == "https://[fd00::5]:6969"


# -- compose -----------------------------------------------------------------------------------

def test_the_unsealer_and_the_agent_are_opt_in_and_hold_no_docker_socket() -> None:
    assert COMPOSE["vault-unsealer"]["profiles"] == ["auto-unseal"]
    assert COMPOSE["orca-flow-agent"]["profiles"] == ["flow"]
    for name in ("vault-unsealer", "orca-flow-agent"):
        service = COMPOSE[name]
        assert "ports" not in service, name
        assert service.get("read_only") is True and service.get("cap_drop") == ["ALL"], name
        assert not any("docker.sock" in v for v in service.get("volumes", [])), name
    assert "./config/vault/unseal-keys:/run/unseal-keys:ro" in COMPOSE["vault-unsealer"]["volumes"]
    assert "./config/flow:/etc/orcastra-flow:ro" in COMPOSE["orca-flow-agent"]["volumes"]


def test_the_backend_defaults_to_flow_orcastra_io() -> None:
    env = COMPOSE["backend"]["environment"]
    assert "FLOW_URL=${FLOW_URL:-https://flow.orcastra.io}" in env
    assert "FLOW_GATEWAY_DOMAIN=${FLOW_GATEWAY_DOMAIN:-flow.orcastra.io}" in env
    assert "./config/flow:/app/flow:rw" in COMPOSE["backend"]["volumes"]


def test_the_tunnel_listener_is_never_published() -> None:
    assert COMPOSE["nginx"]["ports"] == ["${HTTPS_BIND:-0.0.0.0}:${HTTPS_PORT:-6969}:443"]


# -- nginx: the tunnel's listener ---------------------------------------------------------------

def test_nginx_has_a_proxy_protocol_listener_marked_flow() -> None:
    assert "listen 443 ssl;" in CONF and "listen 8443 ssl proxy_protocol;" in CONF
    via = re.search(r"map \$server_port \$orcastra_via \{([^}]*)\}", CONF).group(1)
    assert re.search(r"8443\s+flow;", via) and re.search(r"default\s+lan;", via)


def test_every_hop_overwrites_the_via_header() -> None:
    # A browser's own X-Orcastra-Via never reaches the backend: each location sets it from the port.
    locations = re.findall(r"\n    location [^\n]*\{", CONF)
    assert len(locations) == CONF.count("proxy_set_header X-Orcastra-Via     $orcastra_via;") == 4


def test_the_client_address_falls_back_to_the_peer() -> None:
    block = re.search(r"map \$proxy_protocol_addr \$orcastra_client_addr \{([^}]*)\}", CONF).group(1)
    assert re.search(r'""\s+\$remote_addr;', block) and re.search(r"default\s+\$proxy_protocol_addr;", block)
    assert "$remote_addr;" not in CONF.replace('""      $remote_addr;', "")


def test_the_lan_keeps_its_own_certificate() -> None:
    block = re.search(r"map \$ssl_server_name \$orcastra_cert \{(.*?)\n\}", CONF, re.S).group(1)
    assert re.search(r"default\s+server;", block)
    assert "ssl_certificate     /etc/nginx/certs/$orcastra_cert.crt;" in CONF


# -- the auto-unsealer -------------------------------------------------------------------------

def test_the_unsealer_never_puts_a_share_on_a_command_line() -> None:
    script = (ROOT / "mini" / "vault" / "unseal.sh").read_text()
    assert "--post-file" in script and "--post-data" not in script
    assert "umask 077" in script
    assert subprocess.run(["sh", "-n", str(ROOT / "mini" / "vault" / "unseal.sh")]).returncode == 0


# -- the host updater --------------------------------------------------------------------------

def _req(**over):
    request = {"kind": "mini-update", "instance_id": "inst_0001", "version": "1.0.1", "nonce": "n" * 24,
               "issued_at": 1000, "expires_at": 4000}
    request.update(over)
    return request


def test_a_valid_request_names_the_version() -> None:
    assert updater.check_request(_req(), instance_id="inst_0001", current_version="1.0.0", seen={}, now=2000) == "1.0.1"


@pytest.mark.parametrize("over,current,now", [
    ({"kind": "other"}, "1.0.0", 2000),
    ({"instance_id": "inst_9"}, "1.0.0", 2000),
    ({}, "1.0.0", 5000),                              # expired
    ({"expires_at": 1000 + 2 * 86400}, "1.0.0", 2000),  # window too long
    ({"version": "1.0.0"}, "1.0.0", 2000),            # not newer
    ({"version": "0.9.9"}, "1.0.0", 2000),            # downgrade
    ({"version": "1.0.1;rm -rf /"}, "1.0.0", 2000),
    ({"nonce": "short"}, "1.0.0", 2000),
])
def test_requests_outside_the_rules_are_refused(over, current, now) -> None:
    with pytest.raises(updater.Refused):
        updater.check_request(_req(**over), instance_id="inst_0001", current_version=current, seen={}, now=now)


def test_a_nonce_is_used_once() -> None:
    with pytest.raises(updater.Refused):
        updater.check_request(_req(), instance_id="inst_0001", current_version="1.0.0", seen={"n" * 24: 1}, now=2000)


def test_a_release_sorts_after_its_candidates() -> None:
    assert updater.version_key("1.0.0-rc.2") < updater.version_key("1.0.0") < updater.version_key("1.0.1")


@pytest.mark.skipif(not shutil.which("openssl"), reason="openssl not installed")
def test_only_flows_signature_applies_a_request(tmp_path) -> None:
    key, pub = tmp_path / "k.pem", tmp_path / "update-signing.pub"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True, capture_output=True)
    subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(pub)], check=True, capture_output=True)
    payload, sig = tmp_path / "r.json", tmp_path / "r.json.sig"
    payload.write_text(json.dumps(_req()))
    subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", str(key), "-rawin", "-in", str(payload), "-out", str(sig)],
                   check=True, capture_output=True)
    assert updater.verify_signature(str(payload), str(sig), str(pub))
    payload.write_text(json.dumps(_req(version="9.9.9")))
    assert not updater.verify_signature(str(payload), str(sig), str(pub)), "a changed request no longer verifies"
