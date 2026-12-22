"""Fakes for the network, profile, storage pool and NIC detail routes.

A slow daemon blocks the calling thread (`time.sleep`) on every connect and every daemon call for
`DELAY` seconds; tests set it with monkeypatch. `app()` mounts one real router with its
authorization and fences stubbed open, so what a test observes is the handler's own behaviour.
"""

from __future__ import annotations

import contextlib
import time
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI

from app.core.database import get_db
from app.core.dependencies import check_read_only_mode
from app.core.org_scope import org_scope_dependency
from app.core.rbac import get_current_user
from app.services.activity_logger import get_activity_logger
from app.services.lxd_service import get_lxd_service

HOST = "slow-cluster"
# Seconds each fake connect or daemon call blocks its thread. Zero unless a test sets it.
DELAY = 0.0


def _slow() -> None:
    if DELAY:
        time.sleep(DELAY)


class _Response:
    def __init__(self, body: Dict[str, Any]) -> None:
        self._body = body
        self.status_code = 200

    def json(self) -> Dict[str, Any]:
        return self._body


class _NetworkNode:
    """`client.api.networks[name]` and its `state` child: every call is a slow daemon read."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.state = SimpleNamespace(get=self._state)

    def get(self, params=None, timeout=None):
        _slow()
        return _Response(
            {
                "metadata": {
                    "name": self.name,
                    "type": "bridge",
                    "managed": True,
                    "config": {},
                    "used_by": [],
                    "status": "Created",
                    "project": "default",
                }
            }
        )

    def _state(self, params=None, timeout=None):
        _slow()
        return _Response({"metadata": {"state": "up", "addresses": []}})

    def delete(self, params=None, timeout=None):
        _slow()
        return _Response({})


class _Pool:
    def __init__(self, name: str) -> None:
        self.name = name
        self.driver = "dir"
        self.description = ""
        self.config: Dict[str, str] = {}
        self.used_by: List[str] = []
        self.status = "Created"
        self.resources = SimpleNamespace(get=self._resources)

    def _resources(self):
        _slow()
        return SimpleNamespace(space=SimpleNamespace(used=1, total=2), inodes=None)

    def save(self, wait=False):
        _slow()

    def delete(self, wait=False):
        _slow()


class _Pools:
    def get(self, name: str) -> _Pool:
        _slow()
        return _Pool(name)

    def create(self, config: Dict[str, Any]) -> _Pool:
        _slow()
        return _Pool(config["name"])


class _Client:
    def __init__(self) -> None:
        networks: Dict[str, _NetworkNode] = {}

        class _Networks:
            def __getitem__(self, name: str) -> _NetworkNode:
                return networks.setdefault(name, _NetworkNode(name))

        self.api = SimpleNamespace(networks=_Networks())
        self.storage_pools = _Pools()


class SlowService:
    """Connects slowly on every path: the reconnecting form and the pooled read alike."""

    def __init__(self) -> None:
        self.client = _Client()
        service = self

        class _ConnectionManager:
            def get_client(self, cluster_id, **_kwargs):
                _slow()
                return service.client

        self.connection_manager = _ConnectionManager()

    def get_client_with_reconnect(self, cluster_id: str):
        _slow()
        return self.client

    def ensure_connection(self, cluster_id: str, **_kwargs) -> bool:
        return True


@contextlib.asynccontextmanager
async def _no_lock(*_args, **_kwargs):
    yield


async def _allow(*_args, **_kwargs) -> None:
    return None


def _slow_owner(_client, _kind, project):
    _slow()
    return project or "default"


def app(monkeypatch: pytest.MonkeyPatch, module, service: SlowService) -> FastAPI:
    """One real router, its authorization and fences stubbed open.

    `app.state.calls` records the audit rows ("activity") and cache families cleared
    ("invalidated") so a test can assert what a write left behind.
    """
    calls: Dict[str, List[Any]] = {"activity": [], "invalidated": []}
    for name, value in {
        "verify_cluster_access": lambda host: None,
        "project_is_visible": lambda host, project: True,
        "filter_visible_lxd_references": lambda host, refs: list(refs),
        "tenant_acl_active": lambda: False,
        "serialize_cluster_configuration": _no_lock,
        "assert_cluster_not_migration_fenced": _allow,
        "assert_project_not_migration_fenced": _allow,
        "verify_default_project_write": _allow,
        "verify_whole_cluster_access": _allow,
        "resolve_owner": _slow_owner,
    }.items():
        if hasattr(module, name):
            monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(get_activity_logger(), "log_activity", lambda **kw: calls["activity"].append(kw))
    monkeypatch.setattr(
        module,
        "get_cache_manager",
        lambda: SimpleNamespace(
            get=lambda *a, **k: None,
            set=lambda *a, **k: None,
            get_resource_generation=lambda *a, **k: 0,
            invalidate_resource_cache=lambda *a, **k: calls["invalidated"].extend(a),
            invalidate_instance_cache=lambda *a, **k: calls["invalidated"].append("instances"),
            delete_pattern=lambda *a, **k: None,
        ),
        raising=False,
    )

    async def _db():
        yield object()

    app = FastAPI()
    app.include_router(module.router)
    app.dependency_overrides[get_lxd_service] = lambda: service
    app.dependency_overrides[get_current_user] = lambda: None
    app.dependency_overrides[org_scope_dependency] = lambda: None
    app.dependency_overrides[check_read_only_mode] = lambda: None
    app.dependency_overrides[get_db] = _db
    app.state.calls = calls
    return app


# --- the routers -------------------------------------------------------------------------------


def networks_router(monkeypatch):
    from app.routers import networks

    return networks


def profiles_router(monkeypatch):
    from app.routers import profiles

    def read_profile(_client, name, owner):
        _slow()
        return {"name": name, "config": {}, "devices": {}, "used_by": [], "description": ""}, "etag-1"

    def delete_profile(_client, _name, _owner, _visible_used_by):
        _slow()

    monkeypatch.setattr(profiles, "read_profile_sync", read_profile)
    monkeypatch.setattr(profiles, "delete_profile_sync", delete_profile)
    monkeypatch.setattr(profiles, "refuse_default_operation", lambda host, owner: None)
    return profiles


def storage_pools_router(monkeypatch):
    from app.routers import storage_pools

    def not_clustered(_client) -> bool:
        _slow()
        return False

    monkeypatch.setattr(storage_pools, "is_clustered", not_clustered)
    monkeypatch.setattr(storage_pools, "tenant_acl_can_view_lxd_used_by", lambda acl, host, refs: True)
    return storage_pools


def instances_router(monkeypatch):
    from app.routers import instances

    @contextlib.asynccontextmanager
    async def no_guard(**_kwargs):
        yield

    def read_device(_client, _name, _project, device_name):
        _slow()
        return {"type": "nic", "network": "lxdbr0", "name": device_name}, False

    def check_address(*_args, **_kwargs):
        _slow()

    def write_address(_client, _name, _project, device_name, address, *_args, **_kwargs):
        _slow()
        return {"type": "nic", "network": "lxdbr0", "ipv4.address": address or ""}

    monkeypatch.setattr(instances, "guard_instance_mutation", no_guard)
    monkeypatch.setattr(instances, "_read_instance_device", read_device)
    monkeypatch.setattr(instances, "check_address_for_network", check_address)
    monkeypatch.setattr(instances, "set_nic_address_sync", write_address)
    monkeypatch.setattr(
        instances,
        "get_settings",
        lambda: SimpleNamespace(tenant_perm_enforcement_enabled=False),
    )
    return instances
