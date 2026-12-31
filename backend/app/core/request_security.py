"""
Request security helpers for scanner detection and trusted client IP handling.
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import parse_qsl, unquote

from starlette.requests import Request


DEFAULT_TRUSTED_PROXY_CIDRS = (
    "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,"
    "::1/128,fc00::/7,fe80::/10"
)
LOOPBACK_PROXY_CIDRS = "127.0.0.0/8,::1/128"

CLIENT_IP_HEADERS = (
    "x-orcastra-client-ip",
    "cf-connecting-ip",
    "true-client-ip",
    "x-real-ip",
    "x-forwarded-for",
    "forwarded",
)

TRAVERSAL_TARGETS = (
    "/etc/passwd",
    "/etc/shadow",
    "/proc/self/environ",
    "/proc/self/cmdline",
    "c:/windows/win.ini",
    "windows/win.ini",
)

SENSITIVE_SEGMENTS = {
    ".aws",
    ".azure",
    ".bzr",
    ".config",
    ".docker",
    ".dockerenv",
    ".env",
    ".git",
    ".hg",
    ".netrc",
    ".npmrc",
    ".runtimeconfig.json",
    ".ssh",
    ".svn",
    "adminer.php",
    "composer.json",
    "composer.lock",
    "docker-compose.override.yml",
    "docker-compose.prod.yml",
    "docker-compose.yml",
    "dockerfile",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "id_rsa",
    "package-lock.json",
    "phpinfo.php",
    "server-status",
    "web.config",
}

SENSITIVE_PREFIXES = (
    "/adminer",
    "/actuator",
    "/cgi-bin",
    "/debug",
    "/horizon",
    "/laravel",
    "/phpmyadmin",
    "/telescope",
    "/vendor/phpunit",
    "/wp-admin",
    "/wp-content",
    "/wp-includes",
    "/wp-login",
)

SENSITIVE_SUFFIXES = (
    ".bak",
    ".backup",
    ".conf",
    ".config",
    ".dump",
    ".ini",
    ".old",
    ".orig",
    ".sql",
    ".sqlite",
    ".swp",
    ".tar",
    ".tgz",
)

RISKY_QUERY_KEYS = {
    "dir",
    "directory",
    "download",
    "file",
    "file_path",
    "filepath",
    "filename",
    "include",
    "page",
    "path",
    "template",
}


@dataclass(frozen=True)
class SecurityDecision:
    """Decision returned by scanner and traversal inspection."""

    status_code: int
    reason: str


@dataclass(frozen=True)
class ClientIpResolution:
    """Resolved client IP plus proxy metadata for logs and rate limiting."""

    client_ip: str
    direct_ip: str
    source: str
    trusted_proxy: bool
    # The direct peer is this deployment's own frontend proxy, the only sender of its headers.
    from_frontend: bool = False


# important: the frontend proxy's own headers (x-orcastra-client-ip, the session mark) are believed
# only from the frontend itself. A Cloudflare tunnel connector or a LAN host on a trusted private
# range would otherwise pass a client's copy straight through. None means the frontend's addresses
# are unknown (its name does not resolve, as outside Docker): those headers then keep the trust of
# any trusted proxy, and the startup log says so.
_FRONTEND_PEERS: frozenset[str] | None = None
_FRONTEND_HEADERS = frozenset({"x-orcastra-client-ip"})


def set_frontend_peers(addresses: Iterable[str] | None) -> None:
    """Replace the frontend proxy's known addresses (None: unknown)."""
    global _FRONTEND_PEERS
    if addresses is None:
        _FRONTEND_PEERS = None
        return
    parsed = {str(ip) for ip in (_parse_ip(a) for a in addresses) if ip is not None}
    _FRONTEND_PEERS = frozenset(parsed) if parsed else None


def frontend_peers_known() -> bool:
    return _FRONTEND_PEERS is not None


def refresh_frontend_peers(hosts_text: str | None) -> frozenset[str] | None:
    """Resolve FRONTEND_PROXY_HOSTS (names or addresses) into the frontend's addresses. Blocking.

    A name that does not resolve is skipped; when nothing resolves the set stays unknown.
    """
    found: set[str] = set()
    for raw in (hosts_text or "").split(","):
        host = raw.strip()
        if not host:
            continue
        literal = _parse_ip(host)
        if literal is not None:
            found.add(str(literal))
            continue
        try:
            for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP):
                found.add(str(ipaddress.ip_address(info[4][0])))
        except (OSError, ValueError):
            continue
    if not found and _FRONTEND_PEERS is not None:
        # A lookup that fails once (a DNS hiccup, the frontend mid-recreate) keeps the last answer
        # rather than widening the trust until the next refresh.
        return _FRONTEND_PEERS
    set_frontend_peers(found or None)
    return _FRONTEND_PEERS


FRONTEND_REFRESH_SECONDS = 10.0


FRONTEND_WARN_AFTER_SECONDS = 60.0


async def keep_frontend_peers_fresh(
    hosts_text: str | None,
    interval: float = FRONTEND_REFRESH_SECONDS,
    warn_after: float = FRONTEND_WARN_AFTER_SECONDS,
) -> None:
    """Re-resolve the frontend's addresses, which change when its container is recreated.

    The backend starts before the frontend (the frontend waits for it to be healthy), so the name
    usually does not resolve at first. Only a name still unresolved after `warn_after` seconds is
    reported, once.
    """
    import asyncio
    import logging

    log = logging.getLogger(__name__)
    unresolved_for = 0.0
    warned = False
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.wait_for(asyncio.to_thread(refresh_frontend_peers, hosts_text), timeout=5.0)
        except Exception as exc:  # noqa: BLE001 - a refresh must never end the loop
            log.debug("Frontend address refresh failed: %s", type(exc).__name__)
        if frontend_peers_known():
            unresolved_for = 0.0
            continue
        unresolved_for += interval
        if not warned and unresolved_for >= warn_after:
            warned = True
            log.warning(
                "FRONTEND_PROXY_HOSTS (%s) has not resolved for %.0f s, so the frontend's "
                "client-address header is believed from every trusted proxy, including one that "
                "passes a client's copy through. Set FRONTEND_PROXY_HOSTS to the frontend's name or "
                "address.",
                hosts_text,
                unresolved_for,
            )


def is_frontend_peer(ip_value: str | None) -> bool:
    parsed = _parse_ip(ip_value)
    if parsed is None:
        return False
    known = _FRONTEND_PEERS or frozenset()
    # A loopback peer is this container itself, unless FRONTEND_PROXY_HOSTS names one: on a host where
    # nginx, the frontend and this backend run side by side, each comes from an address of its own.
    if parsed.is_loopback and not any(ipaddress.ip_address(one).is_loopback for one in known):
        return True
    return str(parsed) in known


def decode_repeatedly(value: str, rounds: int = 3) -> str:
    """Decode URL escapes a few times to catch double-encoded probes."""
    decoded = value
    for _ in range(rounds):
        next_value = unquote(decoded)
        if next_value == decoded:
            break
        decoded = next_value
    return decoded


def normalize_request_part(value: str) -> str:
    """Normalize a request path or query value for security matching."""
    return decode_repeatedly(value).replace("\\", "/").lower()


def has_path_traversal(value: str) -> bool:
    """Detect traversal markers and sensitive local file targets."""
    normalized = normalize_request_part(value)
    if "\x00" in normalized or "%00" in value.lower():
        return True

    segments = [segment for segment in normalized.split("/") if segment]
    if ".." in segments:
        return True

    compact = normalized.replace("//", "/")
    return any(target in compact for target in TRAVERSAL_TARGETS)


def _segments(path: str) -> list[str]:
    return [segment for segment in path.strip("/").split("/") if segment]


def is_sensitive_probe(value: str) -> bool:
    """Detect common secret, VCS, framework, and backup-file probes."""
    normalized = normalize_request_part(value).split("?", 1)[0]
    if not normalized.startswith("/"):
        normalized = f"/{normalized}"

    path_segments = _segments(normalized)
    if any(segment in SENSITIVE_SEGMENTS for segment in path_segments):
        return True

    if any(normalized == prefix or normalized.startswith(f"{prefix}/") for prefix in SENSITIVE_PREFIXES):
        return True

    return any(normalized.endswith(suffix) for suffix in SENSITIVE_SUFFIXES)


def _has_risky_query_probe(query: str) -> bool:
    for key, value in parse_qsl(query, keep_blank_values=True):
        if key.lower() not in RISKY_QUERY_KEYS:
            continue
        if has_path_traversal(value) or is_sensitive_probe(value):
            return True
    return False


def inspect_request_target(method: str, path: str, query: str = "") -> SecurityDecision | None:
    """Classify obvious scanner and traversal requests before routing."""
    normalized_path = normalize_request_part(path)

    if method.upper() not in {"GET", "HEAD", "OPTIONS"} and normalized_path in {"", "/"}:
        return SecurityDecision(status_code=405, reason="root_method_probe")

    if has_path_traversal(path) or _has_risky_query_probe(query):
        return SecurityDecision(status_code=404, reason="path_traversal")

    if is_sensitive_probe(path) or _has_risky_query_probe(query):
        return SecurityDecision(status_code=404, reason="sensitive_path_probe")

    return None


def _clean_ip_candidate(value: str | None) -> str | None:
    if not value:
        return None

    candidate = value.strip().strip('"')
    if not candidate or candidate.lower() == "unknown" or candidate.startswith("_"):
        return None

    if candidate.startswith("["):
        end_index = candidate.find("]")
        return candidate[1:end_index] if end_index > 0 else None

    if candidate.count(":") == 1 and "." in candidate.rsplit(":", 1)[0]:
        return candidate.rsplit(":", 1)[0]

    return candidate


def _parse_ip(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    candidate = _clean_ip_candidate(value)
    if not candidate:
        return None
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _trusted_networks(cidr_text: str | None) -> Iterable[ipaddress._BaseNetwork]:
    # important: a configured list replaces the default instead of adding to it. Merged, the
    # default's private ranges would stay trusted whatever was set, and a caller on a private
    # network reaching the backend port directly could name any client address. Loopback is
    # always trusted: it can only be this host.
    cidr_sources = [LOOPBACK_PROXY_CIDRS, cidr_text or DEFAULT_TRUSTED_PROXY_CIDRS]

    seen_cidrs: set[str] = set()
    for cidrs in cidr_sources:
        for raw_cidr in cidrs.split(","):
            raw_cidr = raw_cidr.strip()
            if not raw_cidr or raw_cidr in seen_cidrs:
                continue
            seen_cidrs.add(raw_cidr)
            try:
                yield ipaddress.ip_network(raw_cidr, strict=False)
            except ValueError:
                continue


def _is_trusted_proxy(ip_value: str | None, cidr_text: str | None) -> bool:
    direct_ip = _parse_ip(ip_value)
    if not direct_ip:
        return False
    return any(direct_ip in network for network in _trusted_networks(cidr_text))


def own_address() -> str | None:
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return None


def untrusted_own_network_warning(cidr_text: str | None, *, own_ip: str | None) -> str | None:
    """A startup warning when this backend's own address is outside the trusted proxy list.

    The frontend proxy normally shares the backend's container network. A list that leaves that
    network out stops trusting the frontend, and every browser request is then counted against
    the frontend's one address.
    """
    if not own_ip or _is_trusted_proxy(own_ip, cidr_text):
        return None
    return (
        f"TRUSTED_PROXY_CIDRS does not include this backend's own address ({own_ip}). A proxy on "
        "the same network, such as the frontend, is not trusted to pass the client address, so "
        "every request through it shares one rate-limit bucket and one audit address. List every "
        "proxy in front of the backend, the frontend's network included."
    )


def _is_allowed_forwarded_ip(
    parsed: ipaddress.IPv4Address | ipaddress.IPv6Address,
    allow_private_forwarded_ips: bool,
) -> bool:
    if allow_private_forwarded_ips:
        return True
    return parsed.is_global


def _forwarded_header_values(header_value: str) -> Iterable[str]:
    for forwarded_entry in header_value.split(","):
        for parameter in forwarded_entry.split(";"):
            key, separator, value = parameter.strip().partition("=")
            if separator and key.lower() == "for":
                yield value.strip()


def _header_ip_values(header_name: str, header_value: str) -> Iterable[str]:
    if header_name == "forwarded":
        yield from _forwarded_header_values(header_value)
        return

    yield from (part.strip() for part in header_value.split(","))


def _first_valid_header_ip(
    header_name: str,
    header_value: str | None,
    allow_private_forwarded_ips: bool = False,
) -> str | None:
    if not header_value:
        return None
    for raw_part in _header_ip_values(header_name, header_value):
        parsed = _parse_ip(raw_part)
        if parsed and _is_allowed_forwarded_ip(parsed, allow_private_forwarded_ips):
            return str(parsed)
    return None


def _rightmost_forwarded_ip(
    header_value: str | None,
    trusted_proxy_cidrs: str | None,
    allow_private_forwarded_ips: bool,
) -> str | None:
    """The client in an X-Forwarded-For chain: the rightmost entry no trusted proxy wrote.

    Each proxy appends the address it saw, so everything left of the last trusted hop is whatever
    the client sent. Walking from the right stops at the first entry outside the trusted ranges.
    An unreadable entry ends the walk: nothing to its left can be vouched for. When every entry is
    a trusted range (a LAN client behind a LAN proxy) the leftmost is the client, as nginx's
    real_ip_recursive reads it.
    """
    if not header_value:
        return None
    parts = [part.strip() for part in header_value.split(",") if part.strip()]
    for raw in reversed(parts):
        parsed = _parse_ip(raw)
        if parsed is None:
            return None
        if any(parsed in network for network in _trusted_networks(trusted_proxy_cidrs)):
            continue
        return str(parsed) if _is_allowed_forwarded_ip(parsed, allow_private_forwarded_ips) else None
    leftmost = _parse_ip(parts[0]) if parts else None
    if leftmost is not None and _is_allowed_forwarded_ip(leftmost, allow_private_forwarded_ips):
        return str(leftmost)
    return None


def resolve_client_ip(
    request: Request,
    trusted_proxy_cidrs: str | None = None,
    allow_private_forwarded_ips: bool = False,
) -> ClientIpResolution:
    """Resolve client IP while trusting forwarding headers only from proxies."""
    direct_ip = request.client.host if request.client else "unknown"
    if not _is_trusted_proxy(direct_ip, trusted_proxy_cidrs):
        return ClientIpResolution(
            client_ip=direct_ip,
            direct_ip=direct_ip,
            source="direct",
            trusted_proxy=False,
        )

    # Unknown frontend addresses keep the old rule (see _FRONTEND_PEERS).
    from_frontend = is_frontend_peer(direct_ip) or not frontend_peers_known()
    for header_name in CLIENT_IP_HEADERS:
        if header_name in _FRONTEND_HEADERS and not from_frontend:
            continue
        if header_name == "x-forwarded-for":
            candidate = _rightmost_forwarded_ip(
                request.headers.get(header_name), trusted_proxy_cidrs, allow_private_forwarded_ips
            )
        else:
            candidate = _first_valid_header_ip(
                header_name,
                request.headers.get(header_name),
                allow_private_forwarded_ips,
            )
        if candidate:
            return ClientIpResolution(
                client_ip=candidate,
                direct_ip=direct_ip,
                source=header_name,
                trusted_proxy=True,
                from_frontend=from_frontend,
            )

    return ClientIpResolution(
        client_ip=direct_ip,
        direct_ip=direct_ip,
        source="direct",
        trusted_proxy=True,
        from_frontend=from_frontend,
    )


def get_client_ip(
    request: Request,
    trusted_proxy_cidrs: str | None = None,
    allow_private_forwarded_ips: bool = False,
) -> str:
    """Return the resolved client IP for rate limiting and access logs."""
    return resolve_client_ip(
        request,
        trusted_proxy_cidrs,
        allow_private_forwarded_ips,
    ).client_ip


def get_client_subnet(ip_value: str) -> str | None:
    """Return a subnet key for distributed scanner throttling."""
    parsed = _parse_ip(ip_value)
    if not parsed:
        return None
    prefix = 24 if parsed.version == 4 else 64
    network = ipaddress.ip_network(f"{parsed}/{prefix}", strict=False)
    return str(network)
