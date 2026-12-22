"""A slow cluster never stalls the event loop on the ACL, volume, warning, server, member,
permission, tag, key-cleanup and authentication-check routes.

Same method as test_lxd_detail_routes_leave_the_loop_free.py: the connect and every daemon call
block their thread, and a ticker on the loop measures the longest stretch it went unserved. The
daemon here answers any path with one generous body, since what the routes compute is covered
elsewhere; each case asserts that the daemon was really asked.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest
from fastapi import HTTPException

from app.routers import (
    cluster_members,
    cluster_registration,
    lxd_server,
    lxd_warnings,
    my_keys,
    network_acls,
    permissions,
    storage_volumes,
)
from app.services import tag_service
from tests._lxd_detail_fakes import HOST, app
from tests.test_lxd_detail_routes_leave_the_loop_free import GAP_ALLOWED, _max_loop_gap

SLOW = 0.3
VERBS = {"get", "post", "put", "patch", "delete"}
BODY: Dict[str, Any] = {
    "name": "qa",
    "id": "qa",
    "type": "custom",
    "config": {},
    "description": "",
    "ingress": [],
    "egress": [],
    "used_by": [],
    "groups": ["qa-one", "qa-two"],
    "permissions": [],
    "project": "default",
    "environment": {"server": "lxd", "server_clustered": True},
    "api_extensions": [],
    "auth": "trusted",
}


class _Daemon:
    """Any attribute, any index; an HTTP verb blocks and answers BODY."""

    def __init__(self) -> None:
        self.asked: List[str] = []
        self.host_info = BODY
        self.trusted = True

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return self._verb(name) if name in VERBS else self

    def __getitem__(self, _key: str) -> "_Daemon":
        return self

    def _verb(self, name: str) -> Any:
        def call(*_args: Any, params: Any = None, **_kwargs: Any) -> Any:
            time.sleep(SLOW)
            self.asked.append(name)
            # A write answers without an operation to wait for.
            answer = BODY if name == "get" else {}
            listing = bool(params and params.get("recursion"))
            return SimpleNamespace(
                status_code=200,
                config={},
                save=lambda: None,
                headers={},
                text="",
                json=lambda: {"type": "sync", "metadata": [BODY] if listing else answer},
            )

        return call


class _Service:
    def __init__(self, daemon: _Daemon) -> None:
        self.connection_manager = SimpleNamespace(
            get_client=self._connect, get_node_names=lambda: [HOST], peek_client=lambda _n: None
        )
        self._daemon = daemon

    def _connect(self, *_args: Any, **_kwargs: Any) -> _Daemon:
        time.sleep(SLOW)
        self._daemon.asked.append("connect")
        return self._daemon

    def get_node_resources(self, _node: str) -> Dict[str, Any]:
        self._daemon.api.get()
        return {}


Q = {"params": {"host": HOST}}
VOLUME = {"params": {"host": HOST, "pool": "qa-pool"}}
ROUTES: List[Tuple[Any, str, str, Dict[str, Any]]] = [
    (network_acls.router, "GET", "/network-acls/qa", Q),
    (network_acls.router, "POST", "/network-acls", {**Q, "json": {"name": "qa"}}),
    (network_acls.router, "PUT", "/network-acls/qa", {**Q, "json": {"description": "x"}}),
    (network_acls.router, "DELETE", "/network-acls/qa", Q),
    (storage_volumes.router, "GET", "/storage/volumes/custom/qa", VOLUME),
    (storage_volumes.router, "DELETE", "/storage/volumes/custom/qa", VOLUME),
    (lxd_warnings.router, "GET", "/warnings/qa", Q),
    (lxd_warnings.router, "DELETE", "/warnings/qa", Q),
    (lxd_server.router, "GET", f"/server/{HOST}", {}),
    (lxd_server.router, "GET", f"/server/{HOST}/config", {}),
    (lxd_server.router, "GET", f"/server/{HOST}/resources", {}),
    (lxd_server.router, "PATCH", f"/server/{HOST}/config", {"json": {"user.qa": "1"}}),
    (cluster_members.router, "GET", "/cluster-members", {"params": {"node": HOST}}),
    (cluster_members.router, "GET", "/cluster-members/qa", {"params": {"node": HOST}}),
    (permissions.identities_router, "GET", "/identities/qa", Q),
    (permissions.identities_router, "DELETE", "/identities/tls/qa", Q),
    (permissions.groups_router, "GET", "/groups/qa", Q),
    (permissions.groups_router, "POST", "/groups", {**Q, "json": {"name": "qa"}}),
    (permissions.groups_router, "PATCH", "/groups/qa", {**Q, "json": {"description": "x", "permissions": []}}),
    (permissions.groups_router, "DELETE", "/groups/qa", Q),
    (permissions.groups_router, "POST", "/groups/new/identities", {**Q, "json": {"auth_type": "tls", "identity_id": "qa"}}),
    (permissions.groups_router, "DELETE", "/groups/qa-one/identities/tls/qa", Q),
]


@pytest.mark.parametrize("router,method,path,kwargs", ROUTES, ids=[f"{r[1]} {r[2]}" for r in ROUTES])
async def test_a_slow_cluster_leaves_the_loop_free(monkeypatch, router, method, path, kwargs) -> None:
    daemon = _Daemon()
    module = next(
        m
        for m in (network_acls, storage_volumes, lxd_warnings, lxd_server, cluster_members, permissions)
        if router in vars(m).values()
    )

    # permissions has two routers; app() mounts the one named `router`.
    monkeypatch.setattr(module, "router", router, raising=False)
    mounted = app(monkeypatch, module, _Service(daemon))

    status, gap = await _max_loop_gap(mounted, method, path, **kwargs)
    if gap >= GAP_ALLOWED:
        # A pause of the test process (garbage collection, a busy host) passes; an inline call repeats.
        status, gap = await _max_loop_gap(mounted, method, path, **kwargs)

    assert daemon.asked, f"{method} {path} never asked the cluster: {status}"
    assert status == 200, f"{method} {path} did not complete against the slow daemon: {status}"
    assert gap < GAP_ALLOWED, f"{method} {path} held the event loop for {gap:.2f}s"


async def _gap_of(call: Any) -> Tuple[Any, float]:
    done, worst = asyncio.Event(), 0.0

    async def ticker() -> None:
        nonlocal worst
        while not done.is_set():
            started = time.monotonic()
            await asyncio.sleep(0.01)
            worst = max(worst, time.monotonic() - started - 0.01)

    tick = asyncio.create_task(ticker())
    await asyncio.sleep(0.02)
    try:
        answer = await call
    finally:
        done.set()
        await tick
    return answer, worst


@pytest.mark.parametrize("kind", ["node", "project", "instance"])
async def test_a_tag_sync_leaves_the_loop_free(monkeypatch, kind: str) -> None:
    daemon = _Daemon()
    service = tag_service.TagService(db=None, lxd_service=_Service(daemon))

    async def stored(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(tags=["a", "b"])

    monkeypatch.setattr(service, "get_resource_tags", stored)
    synced, gap = await _gap_of(service._sync_tags_to_lxd(kind, "qa", HOST, "default"))
    assert synced is True and len(daemon.asked) > 1
    assert gap < GAP_ALLOWED


async def test_the_key_group_cleanup_leaves_the_loop_free(monkeypatch) -> None:
    daemon = _Daemon()

    def slow_roster(_vault: Any) -> Any:
        time.sleep(SLOW)
        return [], True

    monkeypatch.setattr(my_keys, "read_key_roster", slow_roster)
    monkeypatch.setattr(my_keys, "get_vault_keys_client", lambda: None)
    answer, gap = await _gap_of(my_keys.cleanup_orphaned_groups(lxd_service=_Service(daemon), _=None, _rbac=None))
    assert "connect" in daemon.asked and answer["deleted_count"] == 0
    assert gap < GAP_ALLOWED


async def test_an_authentication_check_leaves_the_loop_free_and_is_bounded(monkeypatch) -> None:
    def slow_probe(*_args: Any, **_kwargs: Any) -> Any:
        time.sleep(1.0)

    monkeypatch.setattr(cluster_registration, "verify_cluster_access", lambda _c: None)
    monkeypatch.setattr(cluster_registration, "CHECK_AUTH_WALL_SECONDS", 0.3)

    async def check() -> int:
        with pytest.raises(HTTPException) as caught:
            await cluster_registration.check_cluster_authentication(
                SimpleNamespace(cluster_id=HOST),
                cert_manager=SimpleNamespace(probe_connection=slow_probe),
                _rbac=None,
            )
        return caught.value.status_code

    status, gap = await _gap_of(check())
    assert status == 504
    assert gap < GAP_ALLOWED
