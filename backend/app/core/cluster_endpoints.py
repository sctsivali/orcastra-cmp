"""Which servers a cluster endpoint may lead this server to.

A Partner types the endpoint and this server dials it, before any certificate exists and again each
time a client opens. An LXD is private by nature and may run on this host, so the filter for public
URLs (`url_safety.describe_url_risk`) would refuse every real cluster. Two kinds of address are
refused instead: the ones no cluster answers on (link-local, where a cloud's metadata service listens,
unspecified, multicast, reserved), and this deployment's own services, which trust whoever reaches them.

important: an endpoint is judged by the address it reaches. The C library reads one address in many
spellings, and a name can lead anywhere, today somewhere else than when it was registered.
"""

import ipaddress
import os
import re
import socket
from typing import List, Optional, Set, Tuple
from urllib.parse import urlsplit

from app.core.config import get_settings
from app.core.url_safety import BLOCKED_HOSTNAMES, IPAddress, unwrap_address

METADATA_SERVICE = "Endpoint may not name a cloud metadata service"
NOT_TLS = "Endpoint must use the https:// scheme"
NO_CLUSTER_THERE = "Endpoint may not be a link-local, unspecified, multicast or reserved address"
OWN_SERVICE = "Endpoint may not be one of Orcastra's own services"

_LOOPBACK = ipaddress.ip_address("127.0.0.1")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_SERVICE_PORTS = {"http": 80, "ws": 80, "https": 443, "wss": 443, "redis": 6379, "rediss": 6379, "postgresql": 5432}


class ClusterEndpointRefused(ValueError):
    """The endpoint leads somewhere no cluster is. The text says which rule, never which address."""


def _host_port(url: Optional[str]) -> Optional[Tuple[str, int]]:
    try:
        parsed = urlsplit(url or "")
        host = (parsed.hostname or "").rstrip(".")
        port = parsed.port or _SERVICE_PORTS.get(parsed.scheme.split("+")[0].lower())
    except ValueError:
        return None
    return (host, port) if host and port else None


def _literal(host: str) -> Optional[IPAddress]:
    """The address a host is, in any spelling the C library accepts, or None for a name."""
    if host == "localhost" or host.endswith(".localhost"):
        return _LOOPBACK
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def _reached(address: IPAddress) -> IPAddress:
    if address.version == 6 and address in _NAT64:
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return unwrap_address(address)


def _answers(host: str) -> List[IPAddress]:
    """Every address this name or literal leads to. Blocks on a name; empty when it has none."""
    literal = _literal(host)
    if literal is not None:
        return [_reached(literal)]
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return []
    return [_reached(ipaddress.ip_address(str(sockaddr[0]).split("%")[0])) for *_, sockaddr in found]


def _is_own_service(address: IPAddress, port: int, *, resolve: bool) -> bool:
    settings = get_settings()
    if address.is_loopback and str(port) in re.split(r"[,\s]+", settings.internal_service_ports):
        return True
    for url in (settings.vault_addr, settings.redis_url, os.getenv("DATABASE_URL")):
        service = _host_port(url)
        if service is None or service[1] != port:
            continue
        literal = _literal(service[0])
        known = [_reached(literal)] if literal else _answers(service[0]) if resolve else []
        if address in known or (address.is_loopback and any(one.is_loopback for one in known)):
            return True
    return False


def _address_risk(address: IPAddress, port: int, *, resolve: bool) -> Optional[str]:
    if not address.is_loopback and (
        address.is_link_local or address.is_unspecified or address.is_multicast or address.is_reserved
    ):
        return NO_CLUSTER_THERE
    return OWN_SERVICE if _is_own_service(address, port, resolve=resolve) else None


def typed_endpoint_risk(endpoint: str) -> Optional[str]:
    """What is wrong with an endpoint as it is written, without looking a name up."""
    target = _host_port(endpoint)
    if target is None:
        return None
    # important: the certificate pin is what holds a connection to the server that was registered. A
    # plain one has none, so whoever answers next is believed. LXD and Incus serve TLS only.
    if urlsplit(endpoint).scheme != "https":
        return NOT_TLS
    host, port = target
    if host in BLOCKED_HOSTNAMES and host != "localhost":
        return METADATA_SERVICE
    literal = _literal(host)
    return None if literal is None else _address_risk(_reached(literal), port, resolve=False)


def endpoint_risk(endpoint: str) -> Optional[str]:
    """Why this endpoint may not be dialled, or None. Looks names up, so it runs off the event loop.

    A name without an address is no risk: nothing is reached, and a server may be registered before
    it is up.
    """
    typed = typed_endpoint_risk(endpoint)
    target = _host_port(endpoint)
    if typed or target is None:
        return typed
    host, port = target
    addresses: Set[IPAddress] = set(_answers(host))
    # A resolver that knows the local network (mDNS, LLMNR) adds a server's fe80:: address to its real
    # one. It needs a network card to be dialled, so it alone makes no name dangerous.
    usable = {one for one in addresses if not (one.version == 6 and one.is_link_local)} or addresses
    for address in usable:
        risk = _address_risk(address, port, resolve=True)
        if risk:
            return risk
    return None


def require_cluster_endpoint(endpoint: str) -> None:
    risk = endpoint_risk(endpoint)
    if risk:
        raise ClusterEndpointRefused(risk)
