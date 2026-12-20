"""Every API-key path that needs a cluster connects it from Vault when this worker's pool lost it.

`connection_manager.get_client` only reuses connection details held in memory. A backend that
started while Vault was sealed never stored them, so a pool-only read answered "not connected" for
a healthy cluster until something else happened to reconnect it: an Off-Site restore through
/integrations/image-uploads failed its import, and the raw and operation proxies (and MCP through
them) answered 503. These paths go through `connect_or_get_client`, as the image export does,
which reads Vault behind the breaker.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List, Optional

import pytest
from fastapi import HTTPException

APP = Path(__file__).resolve().parents[1] / "app"
CLUSTER = "console-lab"


class Reached(Exception):
    """The path got a client and started using it."""


class FakeService:
    """An LXDService whose pool lost the cluster: only ensure_connection (Vault) brings it back."""

    def __init__(self, *, vault_answers: bool = True) -> None:
        self.vault_answers = vault_answers
        self.connected = False
        self.dials: List[str] = []

        def session_get(*_a: Any, **_k: Any) -> Any:
            raise Reached()

        self.client = SimpleNamespace(
            api=SimpleNamespace(_api_endpoint="https://lab.test:8443/1.0", session=SimpleNamespace(get=session_get, post=session_get)),
        )
        service = self

        class Pool:
            def get_client(self, cluster_id: str, **_kw: Any) -> Optional[Any]:
                return service.client if service.connected and cluster_id == CLUSTER else None

            def get_project_client(self, cluster_id: str, project: str, **_kw: Any) -> Optional[Any]:
                return service.client if service.connected else None

        self.connection_manager = Pool()

    def ensure_connection(self, cluster_id: str, **_kw: Any) -> bool:
        self.dials.append(cluster_id)
        if self.vault_answers:
            self.connected = True
        return self.vault_answers


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch) -> FakeService:
    from app.routers import image_uploads, iso_uploads

    fake = FakeService()
    monkeypatch.setattr(image_uploads, "get_lxd_service", lambda: fake)
    monkeypatch.setattr(iso_uploads, "get_lxd_service", lambda: fake)
    return fake


# ── image uploads: the Off-Site restore ─────────────────────────────────────────────────────


def test_an_image_import_reconnects_instead_of_failing_the_restore(service: FakeService, tmp_path: Path) -> None:
    from app.routers import image_uploads

    staged = tmp_path / "image.tar.gz"
    staged.write_bytes(b"x")
    with pytest.raises(Reached):
        image_uploads._lxd_import_sync(CLUSTER, str(staged), "restored", "default", "", precomputed_fp="a" * 64)
    assert service.dials == [CLUSTER]


def test_an_image_import_still_fails_when_vault_cannot_connect_it(service: FakeService, tmp_path: Path) -> None:
    from app.routers import image_uploads

    service.vault_answers = False
    with pytest.raises(RuntimeError, match="not connected"):
        image_uploads._lxd_import_sync(CLUSTER, str(tmp_path / "missing"), "restored", "default", "")


def test_the_alias_recovery_read_reconnects(service: FakeService) -> None:
    from app.routers import image_uploads

    with pytest.raises(Reached):
        image_uploads._resolve_alias_sync(CLUSTER, "restored", "default")
    service.connected, service.vault_answers = False, False
    assert image_uploads._resolve_alias_sync(CLUSTER, "restored", "default") is None


def test_the_image_store_project_reconnects(service: FakeService, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import image_uploads

    monkeypatch.setattr(image_uploads, "resolve_owner", lambda client, kind, project: "default")
    assert asyncio.run(image_uploads._image_store_project(CLUSTER, "tenant-a")) == ["default"]
    assert service.dials == [CLUSTER]


def test_the_image_store_project_is_503_when_the_cluster_does_not_connect(service: FakeService) -> None:
    from app.routers import image_uploads

    service.vault_answers = False
    with pytest.raises(HTTPException) as refused:
        asyncio.run(image_uploads._image_store_project(CLUSTER, "tenant-a"))
    assert refused.value.status_code == 503


# ── ISO uploads ──────────────────────────────────────────────────────────────────────────────


def test_an_iso_import_reconnects(service: FakeService, tmp_path: Path) -> None:
    from app.routers import iso_uploads

    staged = tmp_path / "disk.iso"
    staged.write_bytes(b"x")
    with pytest.raises(Reached):
        iso_uploads._lxd_import_iso_sync(CLUSTER, str(staged), "default", "qa-iso", "default")
    assert service.dials == [CLUSTER]


def test_the_iso_volume_read_reconnects(service: FakeService) -> None:
    from app.routers import iso_uploads

    with pytest.raises(Reached):
        iso_uploads._resolve_volume_sync(CLUSTER, "default", "qa-iso", "default")


# ── the operation proxy (and MCP through it) ─────────────────────────────────────────────────


def test_the_operation_proxy_reconnects() -> None:
    from app.services.lxd import proxy_operations

    fake = FakeService()
    assert proxy_operations._client_for(fake, CLUSTER, "default", "list_instances") is fake.client
    assert fake.dials == [CLUSTER]


def test_the_operation_proxy_is_503_when_the_cluster_does_not_connect() -> None:
    from app.services.lxd import proxy_operations

    with pytest.raises(HTTPException) as refused:
        proxy_operations._client_for(FakeService(vault_answers=False), CLUSTER, "default", "list_instances")
    assert refused.value.status_code == 503


def test_a_scoped_operation_reconnects_before_it_scopes() -> None:
    from app.services.lxd import proxy_operations

    fake = FakeService()
    assert proxy_operations._client_for(fake, CLUSTER, "tenant-a", "list_instances") is fake.client


# ── no API-key path reads the pool alone any more ───────────────────────────────────────────

# (file, function) pairs on an API-key path. A plain `.get_client` reference there (called or
# handed to run_blocking/partial) is the bug this file is about.
POOL_ONLY_FREE = {
    "routers/image_uploads.py",
    "routers/iso_uploads.py",
    "routers/integrations_image_exports.py",
    "services/lxd/proxy_operations.py",
}
EXTERNAL_PROXIES = {"raw_proxy", "proxy_operation"}


def _pool_reads(tree: ast.AST) -> List[int]:
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and node.attr == "get_client"
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "connection_manager"
    ]


def test_no_api_key_path_reads_the_pool_without_reconnecting() -> None:
    found = []
    for rel in sorted(POOL_ONLY_FREE):
        found += [f"{rel}:{line}" for line in _pool_reads(ast.parse((APP / rel).read_text()))]
    integrations = ast.parse((APP / "routers/integrations.py").read_text())
    for fn in ast.walk(integrations):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name in EXTERNAL_PROXIES:
            found += [f"routers/integrations.py:{line} ({fn.name})" for line in _pool_reads(fn)]
    assert found == [], "use connect_or_get_client (services/lxd/lazy_client.py)"


# ── the grant is checked before any connect ──────────────────────────────────────────────────


async def test_a_key_without_the_cluster_never_dials_it() -> None:
    """A reconnect reads Vault and dials the host; a key whose grant does not name the cluster must
    be refused before either happens, not after."""
    from app.routers.integrations import RawProxyRequest, raw_proxy
    from tests._raw_proxy_fakes import key

    service = FakeService()
    other_cluster = {**key(["*"]), "cluster_permissions": [
        {"cluster_id": "someone-elses", "permissions": ["read", "write", "admin"], "projects": ["*"]},
    ]}
    with pytest.raises(HTTPException) as refused:
        await raw_proxy(
            request=RawProxyRequest(cluster_id=CLUSTER, method="GET", path="/1.0/instances"),
            api_key=other_cluster, lxd_service=service, _=None,
        )
    assert refused.value.status_code in (403, 404)
    assert service.dials == []


async def test_a_key_without_the_cluster_never_dials_it_through_the_operation_proxy() -> None:
    from app.routers.integrations import ProxyRequest, proxy_operation
    from tests._raw_proxy_fakes import key

    service = FakeService()
    other_cluster = {**key(["*"]), "cluster_permissions": [
        {"cluster_id": "someone-elses", "permissions": ["read", "write", "admin"], "projects": ["*"]},
    ]}
    with pytest.raises(HTTPException) as refused:
        await proxy_operation(
            request=ProxyRequest(cluster_id=CLUSTER, operation="list_instances", params={}),
            api_key=other_cluster, lxd_service=service, _=None,
        )
    assert refused.value.status_code in (403, 404)
    assert service.dials == []
