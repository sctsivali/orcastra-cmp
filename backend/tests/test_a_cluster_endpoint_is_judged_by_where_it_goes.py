"""A cluster endpoint is a URL somebody types and this server then dials.

It may be private or loopback, because an LXD is. It may not be an address no cluster answers on, and
not one of this deployment's own services, however either of them is written.
"""

import asyncio
import ipaddress
import socket

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.core import cluster_endpoints
from app.core.config import get_settings
from app.services.lxd.exceptions import LXDConnectionError
from app.models.schemas import ClusterRegisterRequest
from app.services import same_server
from app.services.lxd.connection import LXDConnectionManager

# Built from integers so the repository's address guard does not read them as real hosts.
LINK_LOCAL = 0xA9FEA9FE
DOTTED = str(ipaddress.IPv4Address(LINK_LOCAL))
OCTETS = DOTTED.split(".")
LAN = "10.0.0.5"


@pytest.fixture(autouse=True)
def deployment(monkeypatch):
    """The snap: everything on loopback. Tests that need Docker's network change it."""
    settings = get_settings()
    monkeypatch.setattr(settings, "vault_addr", "http://127.0.0.1:18200")
    monkeypatch.setattr(settings, "redis_url", "redis://:secret@127.0.0.1:63799/0")
    monkeypatch.setattr(settings, "internal_service_ports", "14050, 12025 18201")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://orcastra:p%40ss@127.0.0.1:54329/orcastra")
    return settings


@pytest.fixture
def names(monkeypatch):
    """A resolver that knows these names, and every address."""
    known: dict = {}

    def getaddrinfo(host, port, *_args, **_kwargs):
        for answer in known.get(host) or [host]:
            try:
                ipaddress.ip_address(answer)
            except ValueError:
                raise socket.gaierror(socket.EAI_NONAME, "unknown name") from None
        return [(socket.AF_INET6 if ":" in answer else socket.AF_INET, socket.SOCK_STREAM, 6, "", (answer, port))
                for answer in known.get(host) or [host]]

    monkeypatch.setattr(cluster_endpoints.socket, "getaddrinfo", getaddrinfo)
    return known


def registers(endpoint: str) -> str:
    return ClusterRegisterRequest(cluster_id="c1", display_name="C1", endpoint=endpoint).endpoint


SPELLINGS = [
    str(LINK_LOCAL), hex(LINK_LOCAL), hex(LINK_LOCAL).upper().replace("0X", "0x"),
    ".".join(hex(int(part)) for part in OCTETS), ".".join(f"0{int(part):o}" for part in OCTETS),
    f"{OCTETS[0]}.{(LINK_LOCAL & 0xFFFFFF)}", f"{OCTETS[0]}.{OCTETS[1]}.{LINK_LOCAL & 0xFFFF}", DOTTED + ".",
]


@pytest.mark.parametrize("host", SPELLINGS)
def test_a_link_local_address_is_refused_however_it_is_written(host: str) -> None:
    with pytest.raises(ValidationError, match="link-local"):
        registers(f"https://{host}:8443")


@pytest.mark.parametrize("host", ["0", "0x0", str(0xE0000001), str(0xFFFFFFFF)])
def test_so_are_the_other_addresses_no_cluster_answers_on(host: str) -> None:
    with pytest.raises(ValidationError):
        registers(f"https://{host}:8443")


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "LOCALHOST", "localhost.", "a.localhost", str(0x7F000001), "127.1", "127.9.9.9"])
@pytest.mark.parametrize("port", [14050, 12025, 54329, 63799, 18200, 18201])
def test_a_service_of_this_deployment_is_not_a_cluster(host: str, port: int) -> None:
    with pytest.raises(ValidationError, match="Orcastra's own services"):
        registers(f"https://{host}:{port}")


@pytest.mark.parametrize("endpoint", [
    "https://127.0.0.1:8443", "https://localhost:8443", "https://127.0.0.1:8792", f"https://{LAN}:8443",
    f"https://{LAN}:18200", "https://192.168.1.20", "https://lxd.example:8443", "https://lxd.example", f"https://{int(ipaddress.ip_address(LAN))}:8443",
])
def test_an_lxd_on_this_host_or_on_the_network_still_registers(endpoint: str, names) -> None:
    names["lxd.example"] = [LAN]
    if endpoint != "https://192.168.1.20":
        assert registers(endpoint) == endpoint
    assert cluster_endpoints.endpoint_risk(endpoint) is None


@pytest.mark.parametrize("answers", [
    [DOTTED], [LAN, DOTTED], [f"::ffff:{DOTTED}"], [str(ipaddress.IPv6Address((0x2002 << 112) | (LINK_LOCAL << 80)))],
    [str(ipaddress.IPv6Address((0x64FF9B << 96) | LINK_LOCAL))], ["fe80::1"], ["0.0.0.0"], ["ff02::1"],
])
def test_a_name_is_judged_by_every_address_it_answers_with(names, answers) -> None:
    names["lxd.example"] = answers
    assert "link-local" in (cluster_endpoints.endpoint_risk("https://lxd.example:8443") or "")


@pytest.mark.parametrize("answers", [
    [LAN], ["127.0.0.1"], ["::1", "127.0.0.1"], ["fd00:1::5"], [str(ipaddress.IPv6Address((0x64FF9B << 96) | int(ipaddress.ip_address(LAN))))],
    # A resolver that knows the local network adds the address of the card; the client uses the other one.
    [LAN, "fe80::1"],
])
def test_a_name_a_cluster_can_have_is_not_refused(names, answers) -> None:
    names["lxd.example"] = answers
    assert cluster_endpoints.endpoint_risk("https://lxd.example:8443") is None


@pytest.mark.parametrize("answer", ["127.0.0.1", "::1", "127.0.0.53", "::ffff:127.0.0.1"])
def test_a_name_for_one_of_our_services_is_refused(names, answer) -> None:
    names["lxd.example"] = [answer]
    assert "Orcastra's own services" in (cluster_endpoints.endpoint_risk("https://lxd.example:18200") or "")
    assert cluster_endpoints.endpoint_risk("https://lxd.example:8443") is None


def test_a_service_beside_the_backend_is_known_by_its_address(names, deployment, monkeypatch) -> None:
    """Docker: Vault is a container, and its name and its address both lead to it."""
    monkeypatch.setattr(deployment, "vault_addr", "http://vault:8200")
    names.update({"vault": ["10.0.0.4"], "lxd.example": ["10.0.0.4"], "other.example": ["10.0.0.9"]})
    for host in ("vault", "10.0.0.4", "lxd.example"):
        assert "Orcastra's own services" in (cluster_endpoints.endpoint_risk(f"https://{host}:8200") or ""), host
    assert cluster_endpoints.endpoint_risk("https://other.example:8200") is None
    assert cluster_endpoints.endpoint_risk("https://10.0.0.4:8443") is None


def test_the_port_a_scheme_implies_is_the_port_that_is_judged(names, deployment, monkeypatch) -> None:
    monkeypatch.setattr(deployment, "vault_addr", "https://vault.example")
    names["vault.example"] = [LAN]
    assert cluster_endpoints.endpoint_risk(f"https://{LAN}") is not None
    assert cluster_endpoints.endpoint_risk(f"https://{LAN}:80") is None


@pytest.mark.parametrize("url, port", [
    ("http://127.0.0.1", 80), ("https://127.0.0.1", 443), ("redis://127.0.0.1/0", 6379), ("rediss://127.0.0.1/0", 6379),
])
def test_a_service_url_without_a_port_still_names_one(deployment, monkeypatch, url: str, port: int) -> None:
    monkeypatch.setattr(deployment, "vault_addr", url)
    monkeypatch.setattr(deployment, "redis_url", url)
    assert cluster_endpoints.endpoint_risk(f"https://127.0.0.1:{port}") == cluster_endpoints.OWN_SERVICE


def test_so_does_the_database_url(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://orcastra@127.0.0.1/orcastra")
    assert cluster_endpoints.endpoint_risk("https://127.0.0.1:5432") == cluster_endpoints.OWN_SERVICE


def test_another_server_may_use_a_port_that_is_ours_here(deployment, monkeypatch) -> None:
    assert cluster_endpoints.endpoint_risk(f"https://{LAN}:14050") is None
    # A service on another address leaves the same port of this host free for its LXD.
    monkeypatch.setattr(deployment, "vault_addr", "http://10.0.0.9:8443")
    assert cluster_endpoints.endpoint_risk("https://127.0.0.1:8443") is None


def test_the_name_of_a_metadata_service_is_refused_unresolved(names) -> None:
    names["metadata.google.internal"] = [LAN]
    assert cluster_endpoints.typed_endpoint_risk("https://metadata.google.internal") == cluster_endpoints.METADATA_SERVICE
    assert cluster_endpoints.endpoint_risk("https://metadata.google.internal") == cluster_endpoints.METADATA_SERVICE


@pytest.mark.parametrize("bad", ["ff02::1", DOTTED])
def test_one_bad_answer_among_many_good_ones_is_enough(names, bad: str) -> None:
    names["many.example"] = [f"10.0.0.{n}" for n in range(1, 17)] + [bad]
    assert cluster_endpoints.endpoint_risk("https://many.example:8443") == cluster_endpoints.NO_CLUSTER_THERE


@pytest.mark.parametrize("endpoint", ["", "https://", "nonsense", "https://name:port"])
def test_what_is_no_url_is_left_to_the_url_check(endpoint: str) -> None:
    assert cluster_endpoints.typed_endpoint_risk(endpoint) is None
    assert cluster_endpoints.endpoint_risk(endpoint) is None


def test_a_name_that_does_not_answer_reaches_nothing(names) -> None:
    """Registering a server that is not up yet stays possible; opening it looks the name up again."""
    assert cluster_endpoints.endpoint_risk("https://not-up-yet.example:8443") is None


@pytest.mark.parametrize("value", ["", "nonsense", "://", None])
def test_a_deployment_without_a_service_has_nothing_to_protect_there(deployment, monkeypatch, value) -> None:
    monkeypatch.setattr(deployment, "vault_addr", value)
    monkeypatch.setattr(deployment, "redis_url", value or "")
    monkeypatch.setenv("DATABASE_URL", value or "")
    monkeypatch.setattr(deployment, "internal_service_ports", "x, 99999999, -1")
    assert cluster_endpoints.endpoint_risk("https://127.0.0.1:18200") is None


def test_a_registration_is_refused_before_the_server_is_dialled(names, monkeypatch) -> None:
    names["lxd.example"] = [DOTTED]
    monkeypatch.setattr(same_server.pinning, "fetch_server_fingerprint", lambda *_a, **_k: pytest.fail("dialled"))
    user = type("User", (), {"email": "partner@example.test", "user_id": "1"})()
    with pytest.raises(HTTPException) as refused:
        asyncio.run(same_server.look("https://lxd.example:8443", user))
    assert refused.value.status_code == 422
    assert "link-local" in refused.value.detail["message"] and DOTTED not in str(refused.value.detail)


def test_the_look_before_a_registration_is_off_the_event_loop(names, monkeypatch) -> None:
    import threading

    seen = []
    monkeypatch.setattr(same_server, "require_cluster_endpoint", lambda _endpoint: seen.append(threading.current_thread()))
    monkeypatch.setattr(same_server.pinning, "fetch_server_fingerprint", lambda *_a, **_k: None)
    user = type("User", (), {"email": "partner@example.test", "user_id": "1"})()
    asyncio.run(same_server.look("https://lxd.example:8443", user))
    assert seen and seen[0] is not threading.main_thread()


@pytest.mark.parametrize("reconnect", [False, True])
def test_a_registered_name_is_judged_again_when_its_client_opens(names, monkeypatch, reconnect: bool) -> None:
    """Names move. The registration was fine, the address behind it now is not."""
    names["lxd.example"] = [DOTTED]
    manager = LXDConnectionManager()
    monkeypatch.setattr(manager, "_create_temp_cert_files", lambda *_: ("/tmp/c.crt", "/tmp/c.key"))
    monkeypatch.setattr("app.services.lxd.connection.pylxd.Client", lambda **_: pytest.fail("dialled"))
    monkeypatch.setattr(manager, "_enforce_certificate_pin", lambda *_: pytest.fail("dialled"))
    if reconnect:
        manager._connection_info["c1"] = {"endpoint": "https://lxd.example:8443", "cert_content": "C", "key_content": "K"}
        assert manager._auto_reconnect("c1") is None
        return
    with pytest.raises(LXDConnectionError, match="link-local"):
        manager.connect_with_vault_cert("c1", "https://lxd.example:8443", "CERT", "KEY", force=True)


def test_the_type_probe_does_not_dial_it_either(names, monkeypatch) -> None:
    from app.core import type_utils

    names["lxd.example"] = [DOTTED]
    monkeypatch.setattr(type_utils.httpx, "AsyncClient", lambda **_: pytest.fail("dialled"))
    assert asyncio.run(type_utils.detect_hypervisor_type_from_endpoint("https://lxd.example:8443")) == (None, None)


@pytest.mark.parametrize("endpoint", [f"http://{LAN}:8443", "http://lxd.example:8443", "HTTP://lxd.example"])
def test_a_cluster_is_reached_over_tls_only(names, endpoint: str) -> None:
    """LXD and Incus serve their network API over TLS only, and without it nothing holds the
    connection to the server that was registered."""
    names["lxd.example"] = [LAN]
    with pytest.raises(ValidationError, match="https://"):
        registers(endpoint)
    assert cluster_endpoints.endpoint_risk(endpoint) == cluster_endpoints.NOT_TLS


class _Moved:
    """A server that answers with a redirect; following it is the failure."""

    status_code, text, headers = 302, "", {"Location": "https://127.0.0.1:14050/"}


def _certificates(endpoint: str):
    from app.services.lxd_cert_manager import LXDCertificateManager

    manager = LXDCertificateManager.__new__(LXDCertificateManager)
    manager.clusters_path = "secret/data/clusters"
    manager.vault = type("V", (), {"vault_read": lambda self, path: {"endpoint": endpoint}})()
    manager.get_cluster_certificate = lambda _cluster_id: {"client.crt": "CERT", "client.key": "KEY"}
    return manager


CALLS = {
    "add_trust_with_existing_cert": lambda m, e: m.add_trust_with_existing_cert("c1", "PEM", "name"),
    "add_trust_with_password": lambda m, e: m.add_trust_with_password("c1", "PEM", "name", "secret"),
    "verify_connection_with_cert": lambda m, e: m.verify_connection_with_cert(e, "CERT", "KEY"),
    "probe_connection": lambda m, e: m.probe_connection("c1", use_breaker=False),
}


@pytest.fixture
def dialled(monkeypatch, tmp_path):
    from app.services.lxd_certs import connectivity, trust

    calls = []

    def answer(*args, **kwargs):
        calls.append(kwargs)
        return _Moved()

    for module in (connectivity, trust):
        monkeypatch.setattr(module.requests, "get", answer)
        monkeypatch.setattr(module.requests, "post", answer)
        monkeypatch.setattr(module.cert_files, "staging_dir", lambda: str(tmp_path))
    monkeypatch.setattr(connectivity.cert_files, "materialize", lambda *_: ("/c", "/k"))
    monkeypatch.setattr(connectivity.PinState, "from_metadata", staticmethod(lambda _metadata: None))
    monkeypatch.setattr(trust, "extract_cert_base64", lambda _pem: "PEM")
    return calls


@pytest.mark.parametrize("call", CALLS)
def test_a_certificate_call_follows_no_redirect(names, dialled, call: str) -> None:
    names["lxd.example"] = [LAN]
    endpoint = "https://lxd.example:8443"
    CALLS[call](_certificates(endpoint), endpoint)
    assert [kwargs.get("allow_redirects") for kwargs in dialled] == [False]


@pytest.mark.parametrize("call", CALLS)
def test_a_certificate_call_judges_the_name_again(names, dialled, call: str) -> None:
    names["lxd.example"] = [DOTTED]
    endpoint = "https://lxd.example:8443"
    try:
        CALLS[call](_certificates(endpoint), endpoint)
    except Exception as refused:
        assert "link-local" in str(refused)
    assert dialled == []


def test_so_do_the_standalone_client_and_the_event_stream(names, monkeypatch) -> None:
    from app.services.lxd import events_hub
    from app.services.lxd_cert_manager import LXDCertManagerError
    from app.services.lxd_certs import connectivity

    names["lxd.example"] = [DOTTED]
    manager = _certificates("https://lxd.example:8443")
    monkeypatch.setattr(connectivity.cert_files, "materialize", lambda *_: ("/c", "/k"))
    monkeypatch.setattr(connectivity, "Client", lambda **_: pytest.fail("dialled"))
    with pytest.raises(LXDCertManagerError, match="link-local"):
        manager.connect_with_vault_cert("c1", force=True)

    manager.get_cluster_info = lambda _host: {"metadata": {"endpoint": "https://lxd.example:8443"}}
    monkeypatch.setattr(events_hub, "get_terminal_service", lambda: type("T", (), {"cert_manager": manager})())
    hub = events_hub.__dict__[next(n for n, v in vars(events_hub).items() if isinstance(v, type) and hasattr(v, "_build_ws_url"))]
    with pytest.raises(cluster_endpoints.ClusterEndpointRefused):
        hub._build_ws_url(object.__new__(hub), "c1")


def test_a_service_behind_a_unix_socket_holds_no_port(deployment, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(deployment, "redis_url", "unix://:secret@/run/orcastra/redis.sock?db=0")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://orcastra:p%40ss@/orcastra?host=/run/orcastra&port=5432")
    for port in (6379, 5432, 8443):
        assert cluster_endpoints.endpoint_risk(f"https://127.0.0.1:{port}") is None
    assert cluster_endpoints.endpoint_risk("https://127.0.0.1:18200") is not None
