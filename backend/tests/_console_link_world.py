"""A key, a cluster and the dashboard for the console-link tests, with every outside read faked.

The real routes (POST /integrations/console-tickets, /console-launch/redeem and /tickets) and the
real key gate run; Vault, LXD, the database checks, the migration fence and the audit log are the
World's. Changing the World's key between steps stands in for an operator editing it: `change`
evicts the gate's cache the way evict_api_key_cache does.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core import encryption
from app.core.config import get_settings
from app.core.dependencies import check_read_only_mode
from app.routers import console_launch as launch_router
from app.routers import integrations, integrations_console
from app.services import integration_cluster_checks, key_console_gate, key_console_instance, key_default_view_only
from app.services.key_console_instance import InstanceFacts
from app.services.migration_fence import MigrationFenceConflict

CLUSTER = "lab-1"
PROJECT = "tenant-a"
CONTAINER = "web-1"
VM = "win-1"
KEY_ID = "oak_console"
SECRET = "console-secret-" + "x" * 32
DASHBOARD = "https://console.example.test"
HEADERS = {"X-API-Key-ID": KEY_ID, "X-API-Key-Secret": SECRET}
RUNNING = (103, "Running")
STOPPED = (102, "Stopped")


def make_key(
    capabilities: Optional[Tuple[str, ...]] = ("console.open",),
    projects: Tuple[str, ...] = (PROJECT,),
    permissions: Tuple[str, ...] = ("read", "write"),
    **extra: Any,
) -> Dict[str, Any]:
    """A WHMCS-style key on CLUSTER. `capabilities=None` is a key issued before capabilities."""
    key: Dict[str, Any] = {
        "id": KEY_ID,
        "app_name": "qa-whmcs",
        "is_active": True,
        "cluster_permissions": [{"cluster_id": CLUSTER, "permissions": list(permissions), "projects": list(projects)}],
    }
    if capabilities is not None:
        key["capabilities"] = list(capabilities)
    key.update(extra)
    return key


def _hash(secret: str) -> str:
    return f"hash:{secret}"


@dataclass
class World:
    key: Optional[Dict[str, Any]] = field(default_factory=make_key)
    secret_hash: str = _hash(SECRET)
    instances: Dict[Tuple[str, str], Tuple[str, Tuple[int, str]]] = field(default_factory=lambda: {
        (PROJECT, CONTAINER): ("container", RUNNING),
        (PROJECT, VM): ("virtual-machine", RUNNING),
        ("tenant-b", "other-1"): ("container", RUNNING),
    })
    # volatile.uuid per instance; replacing one stands in for a new instance under the same name.
    uuids: Dict[Tuple[str, str], Optional[str]] = field(default_factory=dict)
    fenced: Set[str] = field(default_factory=set)
    read_only: bool = False
    vault_down: bool = False
    audit: List[Dict[str, Any]] = field(default_factory=list)

    def change(self, **fields: Any) -> None:
        """Edit the stored key (or replace it with `key=None` for a deleted one) and evict it."""
        for name, value in fields.items():
            setattr(self, name, value)
        key_console_gate.forget(KEY_ID)

    def rotate(self) -> None:
        self.change(secret_hash=_hash("a-new-secret"))

    def actions(self, action: str) -> List[Dict[str, Any]]:
        return [r for r in self.audit if r["action"] == action]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    w = World()

    def read_blocking(key_id: str) -> Tuple[Dict[str, Any], str]:
        if w.vault_down:
            raise HTTPException(status_code=503, detail="Authentication backend unavailable")
        if key_id != KEY_ID or w.key is None:
            raise HTTPException(status_code=404, detail="API key not found")
        return dict(w.key), key_console_gate.credential_marker(w.secret_hash)

    async def same(metadata: Dict[str, Any], *_: Any) -> Dict[str, Any]:
        return dict(metadata)

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    async def instance_facts(cluster_id: str, project: str, instance: str) -> InstanceFacts:
        found = w.instances.get((project, instance)) if cluster_id == CLUSTER else None
        if found is None:
            raise HTTPException(status_code=404, detail={"code": "instance_not_found", "message": "not found"})
        instance_type, (code, text) = found
        uuid = w.uuids.get((project, instance), f"uuid-{project}-{instance}")
        return InstanceFacts(instance_type=instance_type, status_code=code, status=text, uuid=uuid)

    async def fence(*, cluster_id: str, project: str, instance_name: str) -> None:
        if instance_name in w.fenced:
            raise MigrationFenceConflict()

    def audit(api_key: Dict[str, Any], **record: Any) -> None:
        w.audit.append({"key_id": api_key.get("id"), **record})

    async def org(_cluster_id: str) -> Tuple[int, str]:
        return 7, "org-seven"

    def presented() -> Dict[str, Any]:
        if w.key is None:
            raise HTTPException(status_code=401, detail="Invalid API key")
        integrations.refuse_an_unusable_key(w.key)
        return dict(w.key)

    def read_only() -> None:
        if w.read_only:
            raise HTTPException(status_code=403, detail="Operation not allowed: Application is in read-only mode")

    monkeypatch.setattr(key_console_gate, "_read_blocking", read_blocking)
    monkeypatch.setattr(key_console_gate, "marker_for_secret", lambda secret: key_console_gate.credential_marker(_hash(secret)))
    monkeypatch.setattr(key_console_gate, "cluster_org", org)
    monkeypatch.setattr(integrations, "_is_revoked_elsewhere", lambda _key_id: False)
    monkeypatch.setattr(integrations, "refuse_a_suspended_install", nothing)
    monkeypatch.setattr(integrations, "key_as_it_may_act_now", same)
    monkeypatch.setattr(integrations, "_audit_key_action", audit)
    monkeypatch.setattr(integrations_console, "_audit_key_action", audit)
    monkeypatch.setattr(integration_cluster_checks, "refuse_a_cluster_not_registered", nothing)
    monkeypatch.setattr(key_default_view_only, "refuse_key_default_operation", nothing)
    monkeypatch.setattr(key_console_instance, "instance_facts", instance_facts)
    monkeypatch.setattr(integrations_console, "assert_instance_not_migration_fenced", fence)
    monkeypatch.setattr(launch_router, "assert_instance_not_migration_fenced", fence)
    monkeypatch.setattr(get_settings(), "public_dashboard_url", DASHBOARD)
    # The deployment's Redis encryption key, which seals the customer a link names.
    monkeypatch.setattr(encryption, "_encryption_instance", encryption.DataEncryption(Fernet.generate_key().decode()))
    w.presented, w.read_only_dependency, w.fence = presented, read_only, fence  # type: ignore[attr-defined]
    key_console_gate._cache.clear()
    yield w
    key_console_gate._cache.clear()


def client(w: World) -> TestClient:
    app = FastAPI()
    app.include_router(integrations_console.router, prefix="/api/v1")
    app.include_router(launch_router.router, prefix="/api/v1")
    app.dependency_overrides[integrations.validate_api_key] = w.presented  # type: ignore[attr-defined]
    app.dependency_overrides[check_read_only_mode] = w.read_only_dependency  # type: ignore[attr-defined]
    return TestClient(app, raise_server_exceptions=False)


def body(instance: str = CONTAINER, kind: str = "terminal", **extra: Any) -> Dict[str, Any]:
    return {
        "cluster_id": CLUSTER, "project": PROJECT, "instance": instance, "kind": kind,
        "subject": {"external_id": "whmcs-client-42", "email": "customer@example.test"}, **extra,
    }


def token_of(launch_url: str) -> str:
    base, _, token = launch_url.partition("#")
    assert base == f"{DASHBOARD}/console-launch" and token
    return token


def mint(http: TestClient, **extra: Any) -> Any:
    return http.post("/api/v1/integrations/console-tickets", json=body(**extra), headers=HEADERS)


def open_session(http: TestClient, **extra: Any) -> Dict[str, Any]:
    minted = mint(http, **extra)
    assert minted.status_code == 201, minted.text
    redeemed = http.post("/api/v1/console-launch/redeem", json={"token": token_of(minted.json()["launch_url"])})
    assert redeemed.status_code == 201, redeemed.text
    return redeemed.json()
