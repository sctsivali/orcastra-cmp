"""GET /clusters/{id} says what actually happened, and keeps the event loop free while it finds out.

A name nobody registered is a 404 the storage layer already logged once at WARNING, so the route
adds no ERROR line of its own. A Vault that cannot be read is the shared 503 (`vault_unavailable`),
not "Cluster not found", which would tell an operator the registration is gone. The record read
(two Vault reads) and the probe (3 s connect, 8 s read, one retry) run on the cluster list's
workers: inline, a silent cluster held every request of the worker for up to 22 s.
"""

import asyncio
import logging
import time

import httpx
import pytest
import requests
from fastapi import FastAPI

from app.core.registry_guard import VAULT_UNAVAILABLE
from app.core.vault_client import VaultClientError
from app.services.lxd_cert_manager import ConnectionProbe, LXDCertManagerError

ROUTER_LOGGER = "app.routers.cluster_registration"


def _storage_failure(vault_error: VaultClientError) -> LXDCertManagerError:
    """What lxd_certs/storage.py raises: the Vault error is the implicit context."""
    try:
        raise vault_error
    except VaultClientError as exc:
        try:
            raise LXDCertManagerError(f"Could not retrieve cluster info: {exc}")
        except LXDCertManagerError as wrapped:
            return wrapped


def _transport_failure() -> VaultClientError:
    try:
        raise requests.ConnectionError("connection refused")
    except requests.ConnectionError:
        try:
            raise VaultClientError("Vault read failed: connection refused", status_code=None)
        except VaultClientError as exc:
            return exc


class _Record:
    def __init__(self, *, fails=None, record_sleep=0.0, probe_sleep=0.0, trusted=False):
        self.fails = fails
        self.record_sleep = record_sleep
        self.probe_sleep = probe_sleep
        self.trusted = trusted

    def get_cluster_info(self, cluster_id, include_cert_content=False):
        time.sleep(self.record_sleep)
        if self.fails is not None:
            raise self.fails
        return {
            "metadata": {"endpoint": "https://host:8443", "display_name": f"{cluster_id} display"},
            "certificate": {"has_certificate": True, "common_name": "orcastra"},
        }

    def probe_connection(self, cluster_id, use_breaker=True):
        time.sleep(self.probe_sleep)
        if self.trusted:
            return ConnectionProbe(True, True, "Certificate trusted and authenticated")
        return ConnectionProbe(False, False, "Cannot connect to LXD endpoint. Check if server is running.")


class _ConnectionManager:
    def get_client(self, cluster_id, *args, **kwargs):
        return None


class _Service:
    connection_manager = _ConnectionManager()


def _app(monkeypatch, record: _Record) -> FastAPI:
    from app.core.org_scope import org_scope_dependency
    from app.core.rbac import get_current_user
    from app.routers import cluster_registration as module
    import app.services.lxd_service as lxd_service_module

    monkeypatch.setattr(lxd_service_module, "get_lxd_service", lambda: _Service())
    monkeypatch.setattr(module, "verify_cluster_access", lambda _cluster_id: None)
    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[module.get_cert_manager] = lambda: record
    app.dependency_overrides[get_current_user] = lambda: None
    app.dependency_overrides[org_scope_dependency] = lambda: None
    return app


async def _get(app: FastAPI, path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


def _router_errors(caplog) -> list:
    return [r for r in caplog.records if r.name == ROUTER_LOGGER and r.levelno >= logging.ERROR]


@pytest.mark.parametrize(
    "vault_error",
    [
        VaultClientError("Vault read failed: 404 Client Error", status_code=404),
        VaultClientError("Refusing Vault path with a traversal or empty segment: 'x'"),
    ],
    ids=["no-record", "refused-path"],
)
def test_a_name_nobody_registered_is_404_without_an_error_line(monkeypatch, caplog, vault_error):
    app = _app(monkeypatch, _Record(fails=_storage_failure(vault_error)))

    response = asyncio.run(_get(app, "/clusters/qa-nobody"))

    assert response.status_code == 404
    assert response.json()["detail"] == "Cluster 'qa-nobody' not found"
    assert _router_errors(caplog) == []


@pytest.mark.parametrize(
    "vault_error",
    [
        VaultClientError("Vault read failed: 503 Server Error", status_code=503),
        VaultClientError("Vault read failed: 500 Server Error", status_code=500),
        _transport_failure(),
    ],
    ids=["sealed", "server-error", "unreachable"],
)
def test_a_vault_that_cannot_be_read_is_the_shared_503(monkeypatch, caplog, vault_error):
    app = _app(monkeypatch, _Record(fails=_storage_failure(vault_error)))

    response = asyncio.run(_get(app, "/clusters/qa-registered"))

    assert response.status_code == 503
    assert response.json()["detail"]["error"] == VAULT_UNAVAILABLE
    assert response.headers["Retry-After"]
    assert response.headers["Cache-Control"] == "no-store"
    assert _router_errors(caplog) == []
    assert any(r.name == ROUTER_LOGGER and r.levelno == logging.WARNING for r in caplog.records)


def test_any_other_vault_refusal_is_a_server_fault(monkeypatch, caplog):
    vault_error = VaultClientError("Vault read failed: 400 Client Error", status_code=400)
    app = _app(monkeypatch, _Record(fails=_storage_failure(vault_error)))

    response = asyncio.run(_get(app, "/clusters/qa-registered"))

    assert response.status_code == 500
    assert "400" not in response.text
    assert _router_errors(caplog)


def test_the_record_read_and_the_probe_leave_the_loop_free(monkeypatch):
    app = _app(monkeypatch, _Record(record_sleep=0.3, probe_sleep=0.3))
    gaps: list = []

    async def scenario():
        done = asyncio.Event()

        async def ticker():
            last = time.monotonic()
            while not done.is_set():
                await asyncio.sleep(0.01)
                now = time.monotonic()
                gaps.append(now - last)
                last = now

        tick = asyncio.create_task(ticker())
        response = await _get(app, "/clusters/qa-slow")
        done.set()
        await tick
        return response

    response = asyncio.run(scenario())

    assert response.status_code == 200
    assert max(gaps) < 0.15, f"the loop stalled for {max(gaps):.2f} s"


def test_a_probe_past_its_wall_answers_the_record_with_an_unfinished_status(monkeypatch):
    from app.routers import cluster_registration as module

    monkeypatch.setattr(module, "_CLUSTER_DETAIL_PROBE_SECONDS", 0.1)
    app = _app(monkeypatch, _Record(probe_sleep=0.6))

    response = asyncio.run(_get(app, "/clusters/qa-silent"))

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "error"
    assert body["error_message"] == module._ROW_UNFINISHED
    assert body["display_name"] == "qa-silent display"


def test_a_record_read_past_its_wall_is_the_shared_503(monkeypatch):
    from app.routers import cluster_registration as module

    monkeypatch.setattr(module, "_CLUSTER_RECORD_TIMEOUT_SECONDS", 0.1)
    app = _app(monkeypatch, _Record(record_sleep=0.6))

    response = asyncio.run(_get(app, "/clusters/qa-vault-slow"))

    assert response.status_code == 503
    assert response.json()["detail"]["error"] == VAULT_UNAVAILABLE


def test_a_full_record_pool_answers_503_with_a_retry(monkeypatch):
    from app.routers import cluster_registration as module

    monkeypatch.setattr(module, "_CLUSTER_RECORD_MAX_IN_FLIGHT", 0)
    app = _app(monkeypatch, _Record())

    response = asyncio.run(_get(app, "/clusters/qa-busy"))

    assert response.status_code == 503
    assert response.headers["Retry-After"]
    assert "busy" in response.json()["detail"].lower()


def test_probes_of_one_slow_cluster_cannot_take_the_record_read_of_another(monkeypatch):
    """A partner can register an endpoint that answers slowly. Its probes are bounded per
    cluster, and record reads have their own workers, so a healthy cluster's record is still
    read and Vault is not reported down."""
    import threading

    from app.routers import cluster_registration as module

    release = threading.Event()

    class _Mixed(_Record):
        def probe_connection(self, cluster_id, use_breaker=True):
            if cluster_id == "qa-slow-peer":
                release.wait(5)
            return super().probe_connection(cluster_id, use_breaker)

    monkeypatch.setattr(module, "_CLUSTER_RECORD_TIMEOUT_SECONDS", 2.0)
    app = _app(monkeypatch, _Mixed())

    async def scenario():
        slow = [asyncio.create_task(_get(app, "/clusters/qa-slow-peer")) for _ in range(24)]
        await asyncio.sleep(0.3)
        healthy = await _get(app, "/clusters/qa-healthy")
        release.set()
        await asyncio.gather(*slow)
        return healthy

    healthy = asyncio.run(scenario())

    assert healthy.status_code == 200, healthy.text
    assert healthy.json()["display_name"] == "qa-healthy display"


def test_the_vault_classification_runs_off_the_loop(monkeypatch):
    """store_failed can look the dashboard's token up in Vault: it runs on the record worker."""
    import threading

    from app.core import vault_token

    loop_thread = threading.get_ident()
    seen: list = []
    real = vault_token.store_failed

    def watched(exc, *, vault_only=False):
        seen.append(threading.get_ident())
        return real(exc, vault_only=vault_only)

    monkeypatch.setattr(vault_token, "store_failed", watched)
    vault_error = VaultClientError("Vault read failed: 503 Server Error", status_code=503)
    app = _app(monkeypatch, _Record(fails=_storage_failure(vault_error)))

    response = asyncio.run(_get(app, "/clusters/qa-registered"))

    assert response.status_code == 503
    assert seen and loop_thread not in seen


def test_a_tripped_probe_never_returns_the_breakers_raw_reason(monkeypatch):
    from app.services.lxd import health
    from app.services.lxd_cert_manager import LXDCertificateManager

    raw = "Certificate retrieval failed: Vault read failed: 404 for url: https://vault/v1/secret/data/clusters/x/certs"
    monkeypatch.setattr(health, "is_tripped", lambda cluster_id: True)
    monkeypatch.setattr(health, "get_reason", lambda cluster_id: raw)
    manager = LXDCertificateManager.__new__(LXDCertificateManager)

    monkeypatch.setattr(health, "get_kind", lambda cluster_id: "offline")
    offline = manager.probe_connection("qa-tripped")
    monkeypatch.setattr(health, "get_kind", lambda cluster_id: health.KIND_UNAUTHORIZED)
    refused = manager.probe_connection("qa-tripped")

    for probe in (offline, refused):
        assert "vault" not in probe.message.lower() and "/v1/" not in probe.message
        assert probe.trusted is False
    assert offline.reachable is False and refused.reachable is True


def test_a_full_probe_pool_answers_the_record_with_an_unfinished_status(monkeypatch):
    from app.routers import cluster_registration as module

    monkeypatch.setattr(module, "_CLUSTER_ROW_MAX_IN_FLIGHT", 0)
    app = _app(monkeypatch, _Record())

    response = asyncio.run(_get(app, "/clusters/qa-busy"))

    assert response.status_code == 200
    assert response.json()["error_message"] == module._ROW_UNFINISHED
