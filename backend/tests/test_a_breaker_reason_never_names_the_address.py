"""A cluster's breaker reason never carries its address or host name.

The reason is shown to every caller of the cluster, tenants included: the shared 503
(`availability.unreachable_detail`), the raw proxy's breaker refusal, the events socket and the
status rows. urllib3 names the peer in more shapes than a pool repr: "Connection to <ip> timed
out", "Failed to resolve '<name>'", a connection object's repr, a certificate's host name. The
exceptions below are built the way requests, urllib3 and pylxd build them on a real failure, and
wrapped the way connection.py wraps them.
"""

from __future__ import annotations

from typing import Any, Callable, List, Optional

import pytest
import requests
from pylxd.exceptions import ClientConnectionFailed
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, MaxRetryError, NameResolutionError, NewConnectionError

from app.core.error_sanitizer import sanitize_error
from app.services.lxd import health
from app.services.lxd.exceptions import LXDConnectionError

CLUSTER = "qa-breaker-reason"
ADDRESS = "192.0.2.10"
NAME = "lxd-central.example.net"


def _wrapped(transport: Exception) -> LXDConnectionError:
    """The error connect_with_vault_cert raises: pylxd's wrapper, re-raised with the cluster id."""
    try:
        try:
            raise transport
        except requests.exceptions.RequestException as req:
            raise ClientConnectionFailed(str(req))
    except ClientConnectionFailed as pylxd_error:
        try:
            raise LXDConnectionError(f"Cannot connect to {CLUSTER}: {pylxd_error}")
        except LXDConnectionError as wrapped:
            return wrapped


def _silent(host: str = ADDRESS) -> Exception:
    pool = HTTPSConnectionPool(host, 8443)
    inner = ConnectTimeoutError(HTTPSConnection(host, 8443), f"Connection to {host} timed out. (connect timeout=2)")
    return requests.exceptions.ConnectTimeout(MaxRetryError(pool, "/1.0", inner))


def _unresolvable() -> Exception:
    pool = HTTPSConnectionPool(NAME, 8443)
    inner = NameResolutionError(NAME, HTTPSConnection(NAME, 8443), OSError(-2, "Name or service not known"))
    return requests.exceptions.ConnectionError(MaxRetryError(pool, "/1.0", inner))


def _refused() -> Exception:
    pool = HTTPSConnectionPool(ADDRESS, 8443)
    inner = NewConnectionError(HTTPSConnection(ADDRESS, 8443), "Failed to establish a new connection: [Errno 111] Connection refused")
    return requests.exceptions.ConnectionError(MaxRetryError(pool, "/1.0", inner))


SHAPES: List[Callable[[], Exception]] = [_silent, _unresolvable, _refused]
IDS = ["silent", "unresolvable", "refused"]


def _leaks(text: str) -> List[str]:
    return [token for token in (ADDRESS, NAME, "8443", "0x") if token in text]


@pytest.fixture(autouse=True)
def _clean_breaker() -> Any:
    health.clear(CLUSTER)
    yield
    health.clear(CLUSTER)


@pytest.mark.parametrize("shape", SHAPES, ids=IDS)
def test_the_sanitizer_removes_every_shape_urllib3_names_a_peer_in(shape: Callable[[], Exception]) -> None:
    for text in (str(shape()), str(_wrapped(shape()))):
        assert _leaks(sanitize_error(text)) == [], sanitize_error(text)


@pytest.mark.parametrize("shape", SHAPES, ids=IDS)
def test_a_recorder_that_passes_the_raw_text_still_stores_no_address(shape: Callable[[], Exception]) -> None:
    health.record_failure(CLUSTER, str(_wrapped(shape())))
    reason = health.get_reason(CLUSTER) or ""
    assert _leaks(reason) == [], reason


def test_what_an_operator_needs_from_a_refusal_is_kept() -> None:
    for kept in (
        "certificate not trusted",
        "Device validation failed for \"eth0\": listen_port 80 is invalid",
        "address 10.0.0.5 is already in use",
        "target_port must be set",
    ):
        assert sanitize_error(kept) == kept


class _Conn:
    """A worker that has never connected and whose dial fails the way the real one does."""

    def __init__(self, failure: Exception) -> None:
        self.failure = failure

    def get_client(self, cluster_id: str, *a: Any, **kw: Any) -> Optional[object]:
        return None

    def connect_with_vault_cert(self, cluster_id: str, **kw: Any) -> Optional[object]:
        raise self.failure


class _Vault:
    def vault_read(self, path: str, use_cache: bool = True) -> dict:
        return {"endpoint": f"https://{ADDRESS}:8443"}


class _Certs:
    vault = _Vault()

    def get_cluster_certificate(self, cluster_id: str) -> dict:
        return {"client.crt": "crt", "client.key": "key"}


@pytest.mark.parametrize(
    "shape,phrase",
    [(_silent, "connect timed out"), (_unresolvable, "connection refused or host unreachable"),
     (_refused, "connection refused or host unreachable")],
    ids=IDS,
)
def test_a_failed_connect_is_recorded_as_a_fixed_phrase(shape: Callable[[], Exception], phrase: str) -> None:
    from app.services.lxd.lxd_service import LXDService

    svc = LXDService.__new__(LXDService)
    svc.connection_manager = _Conn(_wrapped(shape()))
    svc.cert_manager = _Certs()
    assert svc.ensure_connection(CLUSTER) is False
    assert health.get_reason(CLUSTER) == phrase
