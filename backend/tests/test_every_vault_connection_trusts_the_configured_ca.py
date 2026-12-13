"""Every connection to Vault verifies its certificate against VAULT_CACERT when one is set.

The Full installer's Vault listens on TLS signed by the deployment's own CA, and the unseal keys and
the backend's token travel on these connections. Each request names the bundle; none skips
verification, and without the setting the system trust store applies.
"""

from types import SimpleNamespace

import pytest
import requests

from app.core import vault_tls

CA = "/app/config/vault-ca.pem"


class _Answer:
    status_code = 200
    headers = {}

    def json(self):
        return {"data": {"ttl": 3600, "renewable": True, "policies": ["p"]}, "auth": {"lease_duration": 3600},
                "sealed": False, "t": 1, "n": 1, "progress": 0, "initialized": True}

    def close(self):
        return None


@pytest.fixture
def seen(monkeypatch):
    calls = []

    def capture(*args, **kwargs):
        calls.append(kwargs.get("verify", "<absent>"))
        return _Answer()

    for name in ("get", "post", "put", "request"):
        monkeypatch.setattr(requests, name, capture)
    monkeypatch.setattr(vault_tls, "vault_verify", lambda: CA)
    return calls


def test_the_setting_names_the_bundle(monkeypatch):
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(vault_cacert=CA))
    assert vault_tls.vault_verify() == CA


def test_without_the_setting_the_system_store_applies(monkeypatch):
    monkeypatch.setattr("app.core.config.get_settings", lambda: SimpleNamespace(vault_cacert=""))
    monkeypatch.delenv("VAULT_CACERT", raising=False)
    assert vault_tls.vault_verify() is True


def test_the_token_lookup_and_listing_use_it(seen, monkeypatch):
    from app.core import vault_token

    monkeypatch.setattr(vault_token, "vault_verify", lambda: CA)
    vault_token._ask("https://vault.example:8200", "t", "secret/data/clusters")
    vault_token._token_still_lists("https://vault.example:8200", "t", "secret/data/clusters")
    assert seen and set(seen) == {CA}


def test_the_seal_probe_uses_it(seen, monkeypatch):
    from app.core import vault_probe

    monkeypatch.setattr(vault_probe, "vault_verify", lambda: CA)
    vault_probe._ask("https://vault.example:8200")
    assert seen == [CA]


def test_the_renewal_uses_it(seen, monkeypatch):
    from app.services import vault_token_renewal

    monkeypatch.setattr(vault_token_renewal, "vault_verify", lambda: CA)
    vault_token_renewal._renew("https://vault.example:8200", "t")
    assert seen == [CA]


def test_the_client_session_uses_it(monkeypatch):
    from app.core import vault_client

    monkeypatch.setattr(vault_client, "vault_verify", lambda: CA)
    client = vault_client.VaultClient("https://vault.example:8200", "t")
    assert client.session.verify == CA
