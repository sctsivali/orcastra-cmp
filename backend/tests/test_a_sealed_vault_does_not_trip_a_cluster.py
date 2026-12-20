"""A Vault that cannot serve a cluster's certificate is not a cluster that failed.

The instance fan-out reconnects a cluster from Vault when this worker holds no client. While Vault
was sealed that reconnect failed with "Certificate retrieval failed: Vault read failed", and the
fan-out recorded it in the breaker as the cluster's own failure. After the unseal the worker that
held that verdict answered "recently unreachable" to the raw proxy, the operation proxy and the
image import gate until another worker proved the cluster up, or until the dead-cluster probe got
round to it. ensure_connection already tells the two apart; the fan-out now does too.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import requests

from app.core.vault_client import VaultClientError
from app.services.lxd import health
from app.services.lxd.instance import InstanceManager
from app.services.lxd_certs.storage import LXDCertManagerError

HOST = "qa-sealed-host"


def _sealed_read(*_a: Any, **_k: Any) -> Any:
    """What the cert manager raises while Vault is sealed: the wrapper around Vault's 503."""
    try:
        try:
            raise requests.exceptions.RetryError("Max retries exceeded (too many 503 error responses)")
        except requests.RequestException as e:
            raise VaultClientError(f"Vault read failed: {e}", status_code=None)
    except VaultClientError as e:
        raise LXDCertManagerError(f"Certificate retrieval failed: {e}")


def _manager(cert_reader: Any) -> InstanceManager:
    manager = InstanceManager.__new__(InstanceManager)
    manager.connection_manager = SimpleNamespace(
        get_cached_client=lambda _c: None,
        get_client=lambda _c: None,
        connect_with_vault_cert=lambda **_k: pytest.fail("never reached"),
    )
    manager.cert_manager = SimpleNamespace(get_cluster_info=cert_reader, get_cluster_certificate=cert_reader)
    return manager


@pytest.fixture(autouse=True)
def _clean() -> Any:
    health.clear(HOST)
    yield
    health.clear(HOST)


def test_a_sealed_vault_during_the_fan_out_leaves_the_breaker_alone() -> None:
    vms, connected, complete = _manager(_sealed_read)._fetch_vms_from_node_detailed(HOST, "https://h:8443")
    assert (vms, connected, complete) == ([], False, False)
    assert not health.is_tripped(HOST)
    assert health.last_failure(HOST) is None


def test_a_host_that_does_not_answer_still_trips_the_breaker() -> None:
    def peer_down(*_a: Any, **_k: Any) -> Any:
        raise requests.exceptions.ConnectionError("connection refused by the LXD host")

    manager = _manager(lambda *_a, **_k: {"metadata": {"endpoint": "https://h:8443"}, "client.crt": "c", "client.key": "k"})
    manager.connection_manager.connect_with_vault_cert = peer_down
    manager._fetch_vms_from_node_detailed(HOST, "https://h:8443")
    assert health.is_tripped(HOST)


# ── a Vault that cannot serve credentials is asked again only after a pause ─────────────────


class _Service:
    """ensure_connection on an LXDService whose pool is empty and whose Vault is sealed."""

    def __new__(cls, reads: list) -> Any:
        from app.services.lxd import lxd_service

        svc = lxd_service.LXDService.__new__(lxd_service.LXDService)
        svc.connection_manager = SimpleNamespace(get_client=lambda _c, **_k: None)

        def vault_read(path: str) -> Any:
            reads.append(path)
            _sealed_read()

        svc.cert_manager = SimpleNamespace(vault=SimpleNamespace(vault_read=vault_read), get_cluster_certificate=_sealed_read)
        return svc


def test_a_sealed_vault_is_asked_again_only_after_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.lxd import lxd_service

    clock = [100.0]
    monkeypatch.setattr(lxd_service.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(lxd_service, "_vault_wait_until", 0.0)
    reads: list = []
    svc = _Service(reads)

    assert svc.ensure_connection(HOST) is False
    assert len(reads) == 1
    for _ in range(20):  # a burst of requests on a cold worker while Vault is sealed
        assert svc.ensure_connection(HOST) is False
    assert len(reads) == 1, "one Vault round trip per pause, not one per request"
    assert not health.is_tripped(HOST)

    clock[0] += lxd_service.VAULT_RETRY_SECONDS + 0.1
    assert svc.ensure_connection(HOST) is False
    assert len(reads) == 2


def test_a_cluster_failure_does_not_pause_vault_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.lxd import lxd_service

    monkeypatch.setattr(lxd_service, "_vault_wait_until", 0.0)
    svc = lxd_service.LXDService.__new__(lxd_service.LXDService)

    def refused(**_k: Any) -> Any:
        raise requests.exceptions.ConnectionError("connection refused by the LXD host")

    svc.connection_manager = SimpleNamespace(get_client=lambda _c, **_k: None, connect_with_vault_cert=refused)
    svc.cert_manager = SimpleNamespace(
        vault=SimpleNamespace(vault_read=lambda _p: {"endpoint": "https://h:8443"}),
        get_cluster_certificate=lambda _c: {"client.crt": "c", "client.key": "k"},
    )
    assert svc.ensure_connection(HOST) is False
    assert lxd_service._vault_wait_until == 0.0
    assert health.is_tripped(HOST)
