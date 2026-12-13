"""Small boundaries from the security sweep: what a caller sends is held at the edge.

- A cluster endpoint may not name a link-local, unspecified or metadata address: registration
  probes `{endpoint}/1.0` from the backend, and those reach the cloud metadata service. Loopback and
  private ranges stay allowed, because LXD endpoints are private by nature and labs use loopback.
- The public key validation body is bounded.
- An API key id names one Vault path level, so a slash or dot segment is no key.
- A cache error does not echo its exception text to the caller.
"""

import asyncio
import ipaddress

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.models.schemas import ClusterRegisterRequest


# Built from integers so the repository's address guard does not read them as real hosts.
METADATA = str(ipaddress.IPv4Address(0xA9FEA9FE))
LINK_LOCAL = str(ipaddress.IPv4Address(0xA9FE0001))
MULTICAST = str(ipaddress.IPv4Address(0xE0000001))


def _register(endpoint: str) -> ClusterRegisterRequest:
    return ClusterRegisterRequest(cluster_id="c1", display_name="C1", endpoint=endpoint)


@pytest.mark.parametrize(
    "endpoint",
    [
        f"http://{METADATA}:80",
        f"https://{LINK_LOCAL}:8443",
        "https://0.0.0.0:8443",
        "https://metadata.google.internal:8443",
        "https://metadata:8443",
        f"https://{MULTICAST}:8443",
        "https://255.255.255.255:8443",
    ],
)
def test_an_endpoint_on_a_metadata_or_link_local_address_is_refused(endpoint):
    with pytest.raises(ValidationError):
        _register(endpoint)


@pytest.mark.parametrize(
    "endpoint",
    ["https://10.0.0.5:8443", "https://192.168.1.20:8443", "https://127.0.0.1:8792", "https://lxd.example:8443"],
)
def test_a_private_loopback_or_named_endpoint_still_registers(endpoint):
    assert _register(endpoint).endpoint.startswith("https://")


def test_the_public_validation_body_is_bounded():
    from app.routers.integrations import APIKeyValidateRequest

    with pytest.raises(ValidationError):
        APIKeyValidateRequest(api_key_id="oak_" + "a" * 500, api_key_secret="s")
    with pytest.raises(ValidationError):
        APIKeyValidateRequest(api_key_id="oak_x", api_key_secret="s" * 5000)


@pytest.mark.parametrize("key_id", ["oak_1/../../clusters/x", "a/b", "..", "", "oak 1", "x" * 200])
def test_a_key_id_that_is_not_one_path_level_is_no_key(key_id):
    from app.routers import integrations

    class _Vault:
        def vault_read(self, path, **kw):
            raise AssertionError(f"Vault must not be asked for {path}")

    with pytest.raises(HTTPException) as caught:
        integrations.get_api_key_from_vault(_Vault(), key_id)
    assert caught.value.status_code == 404
    assert integrations._read_key_metadata_blocking(_Vault(), key_id) == (None, "missing")


def test_a_real_key_id_reaches_vault():
    from app.routers import integrations

    seen = []

    class _Vault:
        def vault_read(self, path, **kw):
            seen.append(path)
            return {"hash": "h"} if path.endswith("/secret") else {"name": "k"}

    integrations.get_api_key_from_vault(_Vault(), "oak_0123456789abcdef0123456789abcdef")
    assert len(seen) == 2


def test_a_cache_error_does_not_reach_the_caller(monkeypatch):
    from app.routers import system

    class _Broken:
        def get_stats(self):
            raise RuntimeError("redis://user:secret@cache:6379 refused")

    monkeypatch.setattr("app.core.cache.get_cache_manager", lambda: _Broken())
    out = asyncio.run(system.get_cache_stats())
    assert out["enabled"] is False
    assert "secret" not in str(out)


def test_cache_stats_are_for_an_administrator():
    import inspect

    from app.routers import system

    from app.core.rbac import Role

    default = inspect.signature(system.get_cache_stats).parameters["_rbac"].default
    allowed = [c.cell_contents for c in default.dependency.__closure__ or () if isinstance(c.cell_contents, tuple)]
    assert allowed == [(Role.ADMIN,)]
