"""Connect this Mini to Orcastra Flow, the official Orcastra add-on (OAuth 2 code flow with PKCE).

An Administrator starts the flow here; the browser goes to Flow, signs in there and approves the
instance, and comes back to the dashboard with a one-time code. The backend exchanges the code
(with the PKCE verifier it kept) for the instance's credentials over an outbound HTTPS call: Flow
never calls in. The credentials go to FLOW_STATE_DIR, which only the backend writes and the
orca-flow-agent container reads, so the agent can open the tunnel to <slug>.FLOW_GATEWAY_DOMAIN.

Files in FLOW_STATE_DIR (all mode 600, written atomically):
  pending.json            the one flow in progress: hashed state, PKCE verifier, who started it
  connection.json         what the dashboard shows (no secret)
  agent.json              what the agent needs, its token included
  update-signing.pub      Flow's Ed25519 key the host updater checks update requests against
  agent-status.json       written by the agent (read here, never trusted for a decision)

The tunnel is TLS passthrough: TLS, the client certificate and sign-in still end at this Mini's
nginx (its port 8443, PROXY protocol), so the gateway never sees a session or a page.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional
from urllib.parse import urlencode, urlparse

PENDING_TTL_SECONDS = 600
_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,40}[a-z0-9])?$")
_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_TOKEN = re.compile(r"^[A-Za-z0-9._~+/=-]{32,512}$")
_INSTANCE_ID = re.compile(r"^[A-Za-z0-9_-]{4,64}$")

PENDING = "pending.json"
CONNECTION = "connection.json"
AGENT = "agent.json"
SIGNING_KEY = "update-signing.pub"
AGENT_STATUS = "agent-status.json"

# The nginx listener the agent forwards to (PROXY protocol, never published on the host).
LOCAL_SERVICE = "nginx:8443"


class FlowConnectError(Exception):
    """A refusal with a fixed message safe to show. `status` is the HTTP answer for the route."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Pkce:
    verifier: str
    challenge: str


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def new_pkce() -> Pkce:
    verifier = _b64url(secrets.token_bytes(48))  # 64 characters, inside RFC 7636's 43..128
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return Pkce(verifier, challenge)


def _state_hash(state: str) -> str:
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def flow_base(url: str) -> str:
    """FLOW_URL without a trailing slash, or FlowConnectError when it is not a bare https origin."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise FlowConnectError(503, "flow_url_invalid", "FLOW_URL must be an https address.")
    if parsed.query or parsed.fragment or parsed.path not in ("", "/"):
        raise FlowConnectError(503, "flow_url_invalid", "FLOW_URL must be an origin, without a path.")
    return f"https://{parsed.netloc}"


def redirect_uri(dashboard_url: str) -> str:
    parsed = urlparse((dashboard_url or "").strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise FlowConnectError(503, "dashboard_url_invalid", "NEXTAUTH_URL must be the https address operators open.")
    return f"https://{parsed.netloc}/orcastra-flow/callback"


# -- the state directory ------------------------------------------------------------------------

def _path(state_dir: str, name: str) -> str:
    return os.path.join(state_dir, name)


def _write(state_dir: str, name: str, body: str) -> None:
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{name}.", dir=state_dir)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, _path(state_dir, name))
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _write_json(state_dir: str, name: str, data: Dict[str, Any]) -> None:
    _write(state_dir, name, json.dumps(data, indent=2, sort_keys=True) + "\n")


def _read_json(state_dir: str, name: str) -> Optional[Dict[str, Any]]:
    try:
        with open(_path(state_dir, name), encoding="utf-8") as handle:
            data = json.load(handle)
    except (FileNotFoundError, ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _remove(state_dir: str, name: str) -> None:
    try:
        os.unlink(_path(state_dir, name))
    except FileNotFoundError:
        pass


def is_connected(state_dir: str) -> bool:
    """Whether credentials for the tunnel exist. Cheap: read on every bootstrap attempt."""
    return os.path.exists(_path(state_dir, AGENT)) or os.path.exists(_path(state_dir, CONNECTION))


# -- the flow -----------------------------------------------------------------------------------

def start(*, state_dir: str, flow_url: str, client_id: str, dashboard_url: str, started_by: str,
          instance_name: str = "", now: Optional[float] = None) -> str:
    """Begin a connection and return the Flow address the browser opens. Replaces a pending one."""
    if is_connected(state_dir):
        raise FlowConnectError(409, "already_connected", "This Mini is already connected. Disconnect it first.")
    base = flow_base(flow_url)
    callback = redirect_uri(dashboard_url)
    pkce = new_pkce()
    state = _b64url(secrets.token_bytes(32))
    issued = int(now if now is not None else time.time())
    _write_json(state_dir, PENDING, {
        "state_sha256": _state_hash(state),
        "code_verifier": pkce.verifier,
        "redirect_uri": callback,
        "started_by": started_by,
        "issued_at": issued,
        "expires_at": issued + PENDING_TTL_SECONDS,
    })
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": callback,
        "state": state,
        "code_challenge": pkce.challenge,
        "code_challenge_method": "S256",
        "scope": "instance:connect",
    }
    if instance_name:
        query["instance_name"] = instance_name[:80]
    return f"{base}/connect/authorize?{urlencode(query)}"


def take_pending(*, state_dir: str, state: str, caller: str, now: Optional[float] = None) -> Dict[str, Any]:
    """The pending flow this state belongs to, removed so a code is redeemed at most once."""
    pending = _read_json(state_dir, PENDING)
    if not pending:
        raise FlowConnectError(400, "no_pending", "No connection is in progress. Start again from Settings.")
    expected = str(pending.get("state_sha256") or "")
    if not state or not hmac.compare_digest(_state_hash(state), expected):
        raise FlowConnectError(400, "state_mismatch", "This answer does not belong to the connection in progress.")
    _remove(state_dir, PENDING)
    if (now if now is not None else time.time()) > float(pending.get("expires_at") or 0):
        raise FlowConnectError(400, "expired", "The connection took too long. Start again from Settings.")
    if pending.get("started_by") != caller:
        raise FlowConnectError(403, "other_admin", "Another Administrator started this connection.")
    return pending


def validate_grant(grant: Dict[str, Any], gateway_domain: str) -> Dict[str, Any]:
    """Flow's token answer, checked field by field: nothing unchecked reaches the agent's config."""
    if not isinstance(grant, dict):
        raise FlowConnectError(502, "bad_grant", "Orcastra Flow answered with something unexpected.")
    slug = str(grant.get("slug") or "")
    instance_id = str(grant.get("instance_id") or "")
    token = str(grant.get("agent_token") or "")
    host = str(grant.get("public_host") or "").lower().rstrip(".")
    gateway = grant.get("gateway") if isinstance(grant.get("gateway"), dict) else {}
    gw_host = str(gateway.get("server_addr") or "").lower().rstrip(".")
    try:
        gw_port = int(gateway.get("server_port") or 0)
    except (TypeError, ValueError):
        gw_port = 0
    key = str(grant.get("update_signing_key") or "")
    domain = gateway_domain.lower().strip(".")
    problems = []
    if not _SLUG.match(slug):
        problems.append("slug")
    if not _INSTANCE_ID.match(instance_id):
        problems.append("instance_id")
    if not _TOKEN.match(token):
        problems.append("agent_token")
    if host != f"{slug}.{domain}":
        problems.append("public_host")
    if not gw_host or not (gw_host == domain or gw_host.endswith("." + domain)) \
            or not all(_HOST_LABEL.match(label) for label in gw_host.split(".")):
        problems.append("gateway.server_addr")
    if not 1 <= gw_port <= 65535:
        problems.append("gateway.server_port")
    if key and not (key.startswith("-----BEGIN PUBLIC KEY-----") and key.rstrip().endswith("-----END PUBLIC KEY-----")
                    and len(key) < 1024):
        problems.append("update_signing_key")
    if problems:
        raise FlowConnectError(502, "bad_grant", "Orcastra Flow's answer was refused (" + ", ".join(problems) + ").")
    return {"slug": slug, "instance_id": instance_id, "agent_token": token, "public_host": host,
            "gateway_addr": gw_host, "gateway_port": gw_port, "update_signing_key": key}


def store_connection(*, state_dir: str, flow_url: str, grant: Dict[str, Any], connected_by: str,
                     now: Optional[float] = None) -> Dict[str, Any]:
    at = int(now if now is not None else time.time())
    connection = {
        "flow_url": flow_base(flow_url),
        "instance_id": grant["instance_id"],
        "slug": grant["slug"],
        "public_host": grant["public_host"],
        "public_url": f"https://{grant['public_host']}",
        "connected_at": at,
        "connected_by": connected_by,
    }
    agent = {
        "flow_url": connection["flow_url"],
        "instance_id": grant["instance_id"],
        "public_host": grant["public_host"],
        "gateway_addr": grant["gateway_addr"],
        "gateway_port": grant["gateway_port"],
        "agent_token": grant["agent_token"],
        "local_service": LOCAL_SERVICE,
        "proxy_protocol": "v2",
    }
    if grant.get("update_signing_key"):
        _write(state_dir, SIGNING_KEY, grant["update_signing_key"].strip() + "\n")
    _write_json(state_dir, AGENT, agent)
    _write_json(state_dir, CONNECTION, connection)
    return connection


def agent_token(state_dir: str) -> str:
    agent = _read_json(state_dir, AGENT) or {}
    return str(agent.get("agent_token") or "")


def forget_connection(state_dir: str) -> None:
    for name in (AGENT, CONNECTION, SIGNING_KEY, PENDING):
        _remove(state_dir, name)


def status(state_dir: str, flow_url: str) -> Dict[str, Any]:
    connection = _read_json(state_dir, CONNECTION) or {}
    agent_status = _read_json(state_dir, AGENT_STATUS) or {}
    tunnel = str(agent_status.get("tunnel") or "")
    return {
        "connected": bool(connection) or os.path.exists(_path(state_dir, AGENT)),
        "flow_url": connection.get("flow_url") or flow_url,
        "slug": connection.get("slug"),
        "public_url": connection.get("public_url"),
        "connected_at": connection.get("connected_at"),
        "connected_by": connection.get("connected_by"),
        "tunnel": tunnel if tunnel in ("up", "down", "connecting") else "unknown",
        "agent_seen_at": agent_status.get("seen_at") if isinstance(agent_status.get("seen_at"), int) else None,
        "pending": _read_json(state_dir, PENDING) is not None,
    }
