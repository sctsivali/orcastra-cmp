"""A worker that fell back to another Redis encryption key switches to the Vault key once Vault answers.

Each worker resolves its key on first use. One that first needed it while Vault was sealed (every
Mini upgrade, every reboot before an unseal) kept REDIS_ENCRYPTION_KEY or the SECRET_KEY derivation
for its whole life, so Host Health read "configuration degraded" until the backend restarted, and
workers holding different keys could not read each other's cached values. Now the worker adopts
the Vault key when Vault answers, still reads what it cached under the fallback, and a cached value
it cannot read is a miss instead of ciphertext handed back as data.
"""

from __future__ import annotations

import base64
import json
import types
from typing import Any, Dict, List, Optional

import pytest
from cryptography.fernet import Fernet

from app.core import encryption
from app.services.host_health.checks import configuration
from app.services.host_health.context import CheckContext

VAULT_KEY = Fernet.generate_key().decode()
FALLBACK_KEY = Fernet.generate_key().decode()


class FakeVault:
    """requests.get as the key read sees it: sealed (503), no key (404) or the key."""

    def __init__(self) -> None:
        self.state = "sealed"
        self.calls = 0

    def get(self, url: str, **_kwargs: Any) -> Any:
        self.calls += 1
        state = self.state
        status = {"sealed": 503, "missing": 404, "open": 200}[state]

        class Response:
            status_code = status

            def raise_for_status(self) -> None:
                if status >= 400:
                    import requests

                    raise requests.HTTPError(f"{status} Server Error")

            def json(self) -> Dict[str, Any]:
                return {"data": {"data": {"key": VAULT_KEY}}}

        return Response()


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> FakeVault:
    import requests

    fake = FakeVault()
    monkeypatch.setenv("VAULT_ENABLED", "true")
    monkeypatch.setenv("VAULT_ADDR", "http://vault.test:8200")
    monkeypatch.setenv("VAULT_TOKEN", "t")
    monkeypatch.setenv("REDIS_ENCRYPTION_KEY", FALLBACK_KEY)
    monkeypatch.setattr(requests, "get", fake.get)
    monkeypatch.setattr(encryption, "_encryption_instance", None)
    monkeypatch.setattr(encryption, "_last_refresh", float("-inf"))
    return fake


def _fernet_token(value: str) -> bytes:
    """The Fernet token inside the module's outer base64 envelope."""
    return base64.urlsafe_b64decode(value.encode())


def test_a_worker_that_fell_back_adopts_the_vault_key_once_vault_answers(vault: FakeVault) -> None:
    instance = encryption.get_encryption()
    assert (instance.key_source, instance.vault_unreadable) == ("environment", True)
    before = instance.encrypt("written while Vault was sealed")

    vault.state = "open"
    assert encryption.refresh_vault_key() is True

    assert encryption.get_encryption() is instance, "switched in place, so every reference follows"
    assert encryption.encryption_state() == {"key_source": "vault", "vault_unreadable": False}
    assert instance.decrypt(before) == "written while Vault was sealed"
    after = instance.encrypt("written after the switch")
    assert Fernet(VAULT_KEY.encode()).decrypt(_fernet_token(after)) == b"written after the switch"


def test_the_cache_follows_the_same_switch(vault: FakeVault, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import cache

    monkeypatch.setattr(cache, "_encryption_module", None)
    held = cache.get_encryption()
    vault.state = "open"
    encryption.refresh_vault_key()
    assert held is encryption.get_encryption() and held.key_source == "vault"


def test_while_vault_stays_sealed_the_worker_keeps_its_key_and_asks_at_most_every_interval(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(encryption.time, "monotonic", lambda: clock[0])
    instance = encryption.get_encryption()
    key = instance.key
    asked = vault.calls

    assert encryption.refresh_vault_key() is False
    assert encryption.refresh_vault_key() is False
    assert vault.calls == asked + 1, "the second call within the interval does not reach Vault"
    assert (instance.key, instance.key_source, instance.vault_unreadable) == (key, "environment", True)

    clock[0] += encryption.REFRESH_INTERVAL_SECONDS + 1
    vault.state = "open"
    assert encryption.refresh_vault_key() is True


def test_a_forced_refresh_skips_the_interval(vault: FakeVault) -> None:
    encryption.get_encryption()
    assert encryption.refresh_vault_key() is False
    vault.state = "open"
    assert encryption.refresh_vault_key() is False, "still inside the interval"
    assert encryption.refresh_vault_key(force=True) is True


def test_a_vault_that_answers_without_a_key_ends_the_fallback_state(vault: FakeVault) -> None:
    """Vault answered and holds no key: the fallback is this deployment's key for every worker."""
    instance = encryption.get_encryption()
    key = instance.key
    vault.state = "missing"
    assert encryption.refresh_vault_key() is False
    assert (instance.key, instance.key_source, instance.vault_unreadable) == (key, "environment", False)


def test_nothing_is_asked_before_the_key_is_first_used(vault: FakeVault) -> None:
    assert encryption.refresh_vault_key() is False
    assert vault.calls == 0
    assert encryption.encryption_state() is None


def test_a_worker_that_read_vault_at_start_asks_nothing_again(vault: FakeVault) -> None:
    vault.state = "open"
    instance = encryption.get_encryption()
    assert instance.key_source == "vault"
    asked = vault.calls
    assert encryption.refresh_vault_key(force=True) is False
    assert vault.calls == asked


def test_host_health_turns_ok_after_the_switch(vault: FakeVault, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SECRET_KEY", "b" * 64)
    monkeypatch.setenv("NEXTAUTH_SECRET", "c" * 44)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.setattr(configuration.secret_hygiene, "findings", lambda: [])
    ctx = CheckContext(settings=None, store=None, now=1000.0)

    encryption.get_encryption()
    degraded = configuration.check(ctx)
    assert (degraded.status, degraded.severity) == ("degraded", "warning")
    assert "restart the backend" not in degraded.remediation.lower()

    vault.state = "open"
    encryption.refresh_vault_key()
    healed = configuration.check(ctx)
    assert healed.status == "ok"
    assert {f.label: f.value for f in healed.facts}["Redis Encryption Key"] == "from Vault"


def test_a_console_customer_sealed_before_the_switch_still_unseals(vault: FakeVault) -> None:
    from app.core import console_launch

    subject = console_launch.ConsoleSubject(external_id="cust-1", email="c@example.test")
    sealed = console_launch.seal_subject(subject)
    vault.state = "open"
    encryption.refresh_vault_key()
    assert console_launch.unseal_subject(sealed).to_dict() == subject.to_dict()


# ── a cached value this worker cannot read is a miss ─────────────────────────────────────────


class _Redis:
    def __init__(self) -> None:
        self.data: Dict[str, str] = {}

    def get(self, key: str) -> Optional[str]:
        return self.data.get(key)


def _manager(monkeypatch: pytest.MonkeyPatch) -> Any:
    from app.core import cache

    manager = cache.CacheManager.__new__(cache.CacheManager)
    manager.redis_client = _Redis()
    manager.memory_cache = types.SimpleNamespace(get=lambda key: None, delete=lambda key: None)
    manager.key_prefix = "orcastra"
    manager.sensitive_namespaces = {"vault"}
    monkeypatch.setattr(cache, "_encryption_module", None)
    return manager


def test_a_value_sealed_under_a_key_this_worker_lacks_is_a_miss_not_ciphertext(
    vault: FakeVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(monkeypatch)
    encryption.get_encryption()  # this worker holds the fallback key
    foreign = base64.urlsafe_b64encode(Fernet(Fernet.generate_key()).encrypt(b"secret")).decode()
    cache_key = manager._make_key("vault", "secret/data/clusters/c1/metadata")
    manager.redis_client.data[cache_key] = json.dumps({"endpoint": "https://c1:8443", "client_key": foreign})

    assert manager.get("vault", "secret/data/clusters/c1/metadata") is None


def test_a_readable_value_still_decrypts(vault: FakeVault, monkeypatch: pytest.MonkeyPatch) -> None:
    manager = _manager(monkeypatch)
    sealed = encryption.get_encryption().encrypt("pem")
    cache_key = manager._make_key("vault", "secret/data/clusters/c1/metadata")
    manager.redis_client.data[cache_key] = json.dumps({"endpoint": "https://c1:8443", "client_key": sealed})
    assert manager.get("vault", "secret/data/clusters/c1/metadata") == {"endpoint": "https://c1:8443", "client_key": "pem"}


def test_a_plain_value_in_a_sensitive_field_is_left_alone(vault: FakeVault, monkeypatch: pytest.MonkeyPatch) -> None:
    """Older entries and fields that were never encrypted come back as they were stored."""
    manager = _manager(monkeypatch)
    encryption.get_encryption()
    cache_key = manager._make_key("vault", "secret/data/clusters/c1/metadata")
    manager.redis_client.data[cache_key] = json.dumps({"cert_fingerprint": "ab:cd"})
    assert manager.get("vault", "secret/data/clusters/c1/metadata") == {"cert_fingerprint": "ab:cd"}


# ── who asks: every worker's sweep, and the console unseal ──────────────────────────────────


def test_every_workers_sweep_refreshes_the_key_after_a_readable_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import vault_status
    from app.services import metrics_collector as mc

    asked: List[str] = []
    monkeypatch.setattr(encryption, "refresh_vault_key", lambda **_k: asked.append("refresh") or False)
    settings = types.SimpleNamespace(vault_enabled=True, vault_token="t", vault_addr="http://v", vault_clusters_path="secret/data/clusters")
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.core.vault_client.get_vault_client", lambda addr, token: object())
    readable = [True]

    class _CertManager:
        def __init__(self, vault_client: Any, clusters_path: str) -> None:
            pass

        def list_clusters(self, use_cache: bool = True) -> List[str]:
            (vault_status.mark_readable if readable[0] else vault_status.mark_unreadable)()
            return []

    monkeypatch.setattr("app.services.lxd_cert_manager.LXDCertificateManager", _CertManager)
    manager = types.SimpleNamespace(sync_registered_clusters=lambda ids: None)
    collector = mc.MetricsCollector()
    collector._lxd_service = types.SimpleNamespace(connection_manager=manager)
    vault_status.reset()
    try:
        collector._ensure_cluster_connections_blocking()
        assert asked == ["refresh"]
        readable[0] = False
        collector._ensure_cluster_connections_blocking()
        assert asked == ["refresh"], "a registry Vault did not answer is no reason to ask for the key"
    finally:
        vault_status.reset()


async def test_the_refresh_after_an_unseal_asks_for_the_key_first(vault: FakeVault, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from app.services.host_health import service

    encryption.get_encryption()  # a worker that fell back while Vault was sealed
    order: List[str] = []
    monkeypatch.setattr(encryption, "refresh_vault_key", lambda **k: order.append(f"key force={k.get('force')}") or True)

    async def collect(source: str) -> None:
        order.append(f"collect {source}")

    monkeypatch.setattr(service, "collect", collect)
    service.refresh_soon()
    for _ in range(50):
        await asyncio.sleep(0.01)
        if len(order) == 2:
            break
    assert order == ["key force=True", "collect live"]


def test_a_forced_refresh_that_fails_does_not_hold_back_the_sweep(vault: FakeVault) -> None:
    """Right after an unseal Vault may still be finishing its own setup; a forced attempt that
    meets that must not cost the worker its next regular attempt."""
    encryption.get_encryption()
    assert encryption.refresh_vault_key(force=True) is False  # still sealed
    vault.state = "open"
    assert encryption.refresh_vault_key() is True


async def test_the_unseal_refresh_retries_until_vault_serves_the_key(vault: FakeVault, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from app.services.host_health import service

    encryption.get_encryption()
    attempts: List[str] = []
    real = encryption.refresh_vault_key

    def refresh(**kw: Any) -> bool:
        attempts.append("try")
        if len(attempts) == 3:
            vault.state = "open"  # Vault finished its post-unseal setup
        return real(**kw)

    monkeypatch.setattr(encryption, "refresh_vault_key", refresh)
    monkeypatch.setattr(service, "UNSEAL_KEY_RETRY_SECONDS", 0.01)
    collected: List[str] = []

    async def collect(source: str) -> None:
        collected.append(source)

    monkeypatch.setattr(service, "collect", collect)
    service.refresh_soon()
    for _ in range(200):
        await asyncio.sleep(0.01)
        if collected:
            break
    assert encryption.encryption_state() == {"key_source": "vault", "vault_unreadable": False}
    assert len(attempts) == 3 and collected == ["live"]
