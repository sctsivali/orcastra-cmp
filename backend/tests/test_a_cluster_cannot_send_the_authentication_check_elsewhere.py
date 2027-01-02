"""Check Authentication talks to the registered server and to nobody it names.

The endpoint rule judges the address a Partner typed. A server the Partner controls can answer the
check with a redirect to an address that rule refuses, for example a service of this deployment, so
the check must not follow one. It must also keep to the certificate the first answer came with.
"""

import datetime
import http.server
import json
import ssl
import threading
from typing import Callable, Dict, Iterator, List, Tuple

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.models.schemas import ClusterStatus
from app.routers import cluster_registration
from app.services.lxd import cert_files
from app.services.lxd_cert_manager import LXDCertificateManager

TRUSTED = {"type": "sync", "metadata": {"auth": "trusted", "environment": {"server": "lxd"}}}


def _pair(folder, name: str) -> Tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256())
    )
    cert_path, key_path = folder / f"{name}.crt", folder / f"{name}.key"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return str(cert_path), str(key_path)


class _Server:
    """A loopback server that records each path and answers with whatever the test says."""

    def __init__(self, answers: Callable[[str], Tuple[int, Dict[str, str], dict]], tls: Tuple[str, str] | None):
        seen: List[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                seen.append(self.path)
                status, headers, body = answers(self.path)
                payload = json.dumps(body).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_args: object) -> None:
                pass

        self.seen = seen
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*tls)
            self.http.socket = context.wrap_socket(self.http.socket, server_side=True)
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def internal() -> Iterator[_Server]:
    server = _Server(lambda _path: (200, {}, {"type": "sync", "metadata": {"secret": "internal"}}), None)
    yield server
    server.close()


@pytest.fixture
def cluster(tmp_path, internal: _Server) -> Iterator[_Server]:
    moved = {"Location": f"http://127.0.0.1:{internal.port}/secret"}

    def answers(path: str) -> Tuple[int, Dict[str, str], dict]:
        return (200, {}, TRUSTED) if path.startswith("/1.0/instances") else (302, moved, {})

    server = _Server(answers, _pair(tmp_path, "server"))
    yield server
    server.close()


@pytest.fixture
def manager(tmp_path, monkeypatch: pytest.MonkeyPatch, cluster: _Server) -> LXDCertificateManager:
    monkeypatch.setenv(cert_files.CERT_BASE_ENV, str(tmp_path))
    client_cert, client_key = _pair(tmp_path, "client")
    store = LXDCertificateManager.__new__(LXDCertificateManager)
    store.clusters_path = "secret/data/clusters"
    endpoint = f"https://127.0.0.1:{cluster.port}"
    store.vault = type("Vault", (), {"vault_read": lambda self, _path, **_kwargs: {"endpoint": endpoint}})()
    pair = {"client.crt": open(client_cert).read(), "client.key": open(client_key).read()}
    store.get_cluster_certificate = lambda _cluster_id: pair
    return store


def test_the_check_does_not_follow_the_servers_redirect(
    manager: LXDCertificateManager, cluster: _Server, internal: _Server,
) -> None:
    answer = cluster_registration._authenticate_cluster("c1", manager)
    assert internal.seen == []
    assert "/1.0/instances" in cluster.seen and "/1.0" in cluster.seen
    assert (answer.status, answer.authenticated, answer.server_info) == (ClusterStatus.ERROR, False, None)


def test_the_client_it_opens_keeps_to_the_certificate_it_saw(
    manager: LXDCertificateManager, cluster: _Server, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.lxd_cert_manager import LXDCertManagerError
    from app.services.lxd_certs import connectivity

    monkeypatch.setattr(connectivity, "fetch_server_fingerprint", lambda *_args, **_kwargs: "ab" * 32)
    with pytest.raises(LXDCertManagerError):
        manager.connect_with_vault_cert("c1", force=True)
    assert cluster.seen == []
