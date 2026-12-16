"""A key, a cluster, the allow-list and a guest for the `instance.credentials` tests.

The real routes (POST /integrations/instance-credentials, GET .../sources, and the Settings routes
under /credential-sources) run with the real gate, budgets, parsers and worker pool. The key store,
the cluster, the shared rate-limit store and the audit log are the World's; the allow-list is a real
table on in-memory SQLite.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.auth import AuthenticatedUser
from app.core.database import get_db
from app.core.dependencies import check_read_only_mode
from app.core.rbac import get_current_user
from app.models.credential_source_models import CredentialSource
from app.routers import credential_sources as settings_router
from app.routers import integrations, integrations_instance_credentials as key_router
from app.services import integration_cluster_checks, key_console_gate, key_default_view_only
from app.services.instance_credentials import budget, cooldown, reader, sources
from tests._sqlite_session import sqlite_session

CLUSTER = "lab-1"
PROJECT = "tenant-a"
INSTANCE = "web-1"
KEY_ID = "oak_creds"
HEADERS = {"X-API-Key-ID": KEY_ID, "X-API-Key-Secret": "creds-secret-" + "x" * 32}
CANARY = "canary-never-logged"
ENV_FILE = f"ADMIN_USER=admin\nADMIN_PASSWORD='{CANARY}'\nUNLISTED_KEY=not-allow-listed\n".encode()
ADMIN = AuthenticatedUser(user_id="admin", email="admin@op.test", groups=["role_admin"])
PARTNER = AuthenticatedUser(user_id="partner", email="partner@op.test", groups=["role_partner"])
TENANT = AuthenticatedUser(user_id="tenant", email="tenant@op.test", groups=["role_tenant"])


def make_key(
    capabilities: Optional[Tuple[str, ...]] = ("instance.credentials",),
    projects: Tuple[str, ...] = (PROJECT,),
    permissions: Tuple[str, ...] = ("read", "write"),
    **extra: Any,
) -> Dict[str, Any]:
    """A billing-style key on CLUSTER. `capabilities=None` is a key issued before capabilities."""
    key: Dict[str, Any] = {
        "id": KEY_ID, "app_name": "qa-billing", "app_type": "custom", "is_active": True,
        "cluster_permissions": [{"cluster_id": CLUSTER, "permissions": list(permissions), "projects": list(projects)}],
    }
    if capabilities is not None:
        key["capabilities"] = list(capabilities)
    key.update(extra)
    return key


@dataclass
class World:
    key: Optional[Dict[str, Any]] = field(default_factory=make_key)
    # What the guest holds at the path: bytes, or a reader state / exception to answer with.
    guest: Any = ENV_FILE
    guest_paths: List[str] = field(default_factory=list)
    user: Optional[AuthenticatedUser] = ADMIN
    read_only: bool = False
    budget_store_down: bool = False
    view_only_default: bool = False
    counters: Dict[str, int] = field(default_factory=dict)
    audit: List[Dict[str, Any]] = field(default_factory=list)
    settings_audit: List[Dict[str, Any]] = field(default_factory=list)
    db: Any = None

    def actions(self, action: str) -> List[Dict[str, Any]]:
        return [r for r in self.audit if r["action"] == action]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    w = World(db=sqlite_session(CredentialSource))

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    async def view_only(api_key: Dict[str, Any], cluster_id: str, projects: List[str]) -> None:
        if w.view_only_default:
            raise HTTPException(status_code=403, detail="default is view only for this key")

    async def org(_cluster_id: str) -> Tuple[int, str]:
        return 7, "org-seven"

    def audit(api_key: Dict[str, Any], **record: Any) -> None:
        w.audit.append({"key_id": api_key.get("id"), **record})

    class _SettingsAudit:
        def log_activity(self, **record: Any) -> str:
            w.settings_audit.append(record)
            return "evt"

    def presented() -> Dict[str, Any]:
        if w.key is None:
            raise HTTPException(status_code=401, detail="Invalid API key")
        integrations.refuse_an_unusable_key(w.key)
        return dict(w.key)

    def read_only() -> None:
        if w.read_only:
            raise HTTPException(status_code=403, detail="Operation not allowed: Application is in read-only mode")

    def shared_allow(bucket: str, limit: int, window: int) -> Optional[bool]:
        if w.budget_store_down:
            return None
        w.counters[bucket] = w.counters.get(bucket, 0) + 1
        return w.counters[bucket] <= limit

    def read_blocking(cluster_id: str, project: str, instance: str, path: str) -> reader.GuestFile:
        w.guest_paths.append(path)
        if cluster_id != CLUSTER or instance != INSTANCE:
            raise reader.refusal("instance_not_found", 404, "not found")
        if isinstance(w.guest, BaseException):
            raise w.guest
        if isinstance(w.guest, reader.GuestFile):
            return w.guest
        return reader.GuestFile(reader.PRESENT, w.guest)

    async def db_dependency():
        yield w.db

    monkeypatch.setattr(integrations, "_is_revoked_elsewhere", lambda _key_id: False)
    monkeypatch.setattr(integration_cluster_checks, "refuse_a_cluster_not_registered", nothing)
    monkeypatch.setattr(key_default_view_only, "refuse_key_default_operation", view_only)
    monkeypatch.setattr(key_console_gate, "cluster_org", org)
    monkeypatch.setattr(key_router, "_audit_key_action", audit)
    monkeypatch.setattr(budget, "_shared_allow", shared_allow)
    monkeypatch.setattr(reader, "_read_blocking", read_blocking)
    # A timeout in one test must not leave an instance resting in the next.
    monkeypatch.setattr(cooldown, "_shared_store", lambda: None)
    cooldown.forget_local()
    monkeypatch.setattr(sources, "get_activity_logger", lambda: _SettingsAudit())
    monkeypatch.setattr(settings_router, "get_activity_logger", lambda: _SettingsAudit())
    w.presented, w.read_only_dependency, w.db_dependency = presented, read_only, db_dependency  # type: ignore[attr-defined]
    yield w


def client(w: World) -> TestClient:
    app = FastAPI()
    app.include_router(key_router.router, prefix="/api/v1")
    app.include_router(settings_router.router, prefix="/api/v1")
    app.dependency_overrides[integrations.validate_api_key] = w.presented  # type: ignore[attr-defined]
    app.dependency_overrides[check_read_only_mode] = w.read_only_dependency  # type: ignore[attr-defined]
    app.dependency_overrides[get_db] = w.db_dependency  # type: ignore[attr-defined]
    app.dependency_overrides[get_current_user] = lambda: w.user
    return TestClient(app, raise_server_exceptions=False)


async def add_source(w: World, source_id: str = "wordpress", **fields: Any) -> CredentialSource:
    values: Dict[str, Any] = {
        "label": "WordPress admin", "path": "/root/.app-credentials.env", "format": "env",
        "keys": ["ADMIN_USER", "ADMIN_PASSWORD"], "enabled": True, **fields,
    }
    return await sources.create_source(w.db, source_id, values, "admin@op.test")


def body(**extra: Any) -> Dict[str, Any]:
    return {"cluster_id": CLUSTER, "project": PROJECT, "instance": INSTANCE, "source_id": "wordpress", **extra}


def ask(http: TestClient, **extra: Any) -> Any:
    return http.post("/api/v1/integrations/instance-credentials", json=body(**extra), headers=HEADERS)
