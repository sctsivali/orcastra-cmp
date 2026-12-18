"""A key downloads a private image whole only when it was granted `image.export`.

Driven through the real route with the real gate: the capability is explicit-only, the grant must
reach `write` on the cluster for the project, a start spends an hourly budget that fails closed,
a worker relays a bounded number of streams at once, only unified images stream, and every start,
refusal and finished stream lands in the audit trail with the bytes it carried.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.api_key_capabilities import (
    APP_TYPE_CAPABILITIES,
    CAPABILITIES,
    ELEVATED_CAPABILITIES,
    ELEVATED_REASONS,
    GUEST_ACCESS_CAPABILITIES,
)
from app.core.guest_data_export import guest_data_capability_for
from app.core.sale_term import READ_ONLY
from app.routers import integrations, integrations_image_exports as exports
from app.services import integration_cluster_checks, key_console_gate, key_default_view_only
from app.services.key_paid_term import PURCHASE_CLUSTERS

CLUSTER = "lab-1"
PROJECT = "tenant-a"
KEY_ID = "oak_offsite"
HEADERS = {"X-API-Key-ID": KEY_ID, "X-API-Key-Secret": "offsite-secret-" + "x" * 32}
IMAGE = b"unified-image-bytes-" * 200_000  # ~3.8 MiB, several relay chunks
FINGERPRINT = hashlib.sha256(IMAGE).hexdigest()
AUDIT = "integration.image.export"


def make_key(
    capabilities: Optional[Tuple[str, ...]] = ("inventory.read", "lxd.proxy", "image.export"),
    projects: Tuple[str, ...] = (PROJECT,),
    permissions: Tuple[str, ...] = ("read", "write"),
    **extra: Any,
) -> Dict[str, Any]:
    key: Dict[str, Any] = {
        "id": KEY_ID, "app_name": "orcahub", "app_type": "orcahub", "is_active": True,
        "cluster_permissions": [{"cluster_id": CLUSTER, "permissions": list(permissions), "projects": list(projects)}],
    }
    if capabilities is not None:
        key["capabilities"] = list(capabilities)
    key.update(extra)
    return key


class _Response:
    def __init__(self, status: int, *, json_body: Any = None, body: bytes = b"", headers: Optional[Dict[str, str]] = None,
                 fail_after: Optional[int] = None) -> None:
        self.status_code = status
        self._json = json_body
        self._body = body
        self.headers = headers or {}
        self.closed = False
        self._fail_after = fail_after

    def json(self) -> Any:
        return self._json

    def iter_content(self, size: int) -> Iterator[bytes]:
        for start in range(0, len(self._body), size):
            if self._fail_after is not None and start >= self._fail_after:
                raise ConnectionError("cluster reset the stream")
            yield self._body[start:start + size]

    def close(self) -> None:
        self.closed = True


@dataclass
class World:
    key: Optional[Dict[str, Any]] = field(default_factory=make_key)
    image: bytes = IMAGE
    image_type: str = "virtual-machine"
    content_type: str = "application/octet-stream"
    fail_after: Optional[int] = None
    budget_store_down: bool = False
    view_only_default: bool = False
    cluster_down: bool = False
    counters: Dict[str, int] = field(default_factory=dict)
    requests: List[Tuple[str, Dict[str, Any]]] = field(default_factory=list)
    streams: List[_Response] = field(default_factory=list)
    audit: List[Dict[str, Any]] = field(default_factory=list)

    def actions(self) -> List[Dict[str, Any]]:
        return [r for r in self.audit if r["action"] == AUDIT]


class _Session:
    def __init__(self, world: World) -> None:
        self.world = world

    def get(self, url: str, **kwargs: Any) -> _Response:
        self.world.requests.append((url, kwargs))
        path = url.split("/1.0", 1)[1]
        image_path = f"/images/{FINGERPRINT}"
        bare, _, query = path.partition("?")
        if PROJECT != "default":
            assert query == f"project={PROJECT}", url
        if bare == image_path:
            return _Response(200, json_body={"metadata": {
                "fingerprint": FINGERPRINT, "size": len(self.world.image), "type": self.world.image_type,
                "architecture": "x86_64",
            }})
        if bare == f"{image_path}/export":
            assert kwargs.get("stream") is True, "an export is never buffered whole"
            stream = _Response(200, body=self.world.image, fail_after=self.world.fail_after, headers={
                "Content-Type": self.world.content_type, "Content-Length": str(len(self.world.image)),
            })
            self.world.streams.append(stream)
            return stream
        return _Response(404, json_body={"error": "not found"})


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    w = World()

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    async def view_only(api_key: Dict[str, Any], cluster_id: str, projects: List[str]) -> None:
        if w.view_only_default:
            raise HTTPException(status_code=403, detail="default is view only for this key")

    async def org(_cluster_id: str) -> Tuple[int, str]:
        return 7, "org-seven"

    def audit(api_key: Dict[str, Any], **record: Any) -> None:
        w.audit.append({"key_id": api_key.get("id"), **record})

    def presented() -> Dict[str, Any]:
        if w.key is None:
            raise HTTPException(status_code=401, detail="Invalid API key")
        integrations.refuse_an_unusable_key(w.key)
        return dict(w.key)

    def shared_allow(bucket: str, limit: int, window: int) -> Optional[bool]:
        if w.budget_store_down:
            return None
        w.counters[bucket] = w.counters.get(bucket, 0) + 1
        return w.counters[bucket] <= limit

    def cluster_session(cluster_id: str) -> Tuple[str, Any]:
        if w.cluster_down:
            raise ConnectionError("no route to host")
        return "https://lxd.test:8443/1.0", _Session(w)

    monkeypatch.setattr(integrations, "_is_revoked_elsewhere", lambda _key_id: False)
    monkeypatch.setattr(integration_cluster_checks, "refuse_a_cluster_not_registered", nothing)
    monkeypatch.setattr(key_default_view_only, "refuse_key_default_operation", view_only)
    monkeypatch.setattr(key_console_gate, "cluster_org", org)
    monkeypatch.setattr(exports, "_audit_key_action", audit)
    monkeypatch.setattr(exports, "_shared_allow", shared_allow)
    monkeypatch.setattr(exports, "_cluster_session", cluster_session)
    monkeypatch.setattr(exports, "_active", 0)
    w.presented = presented  # type: ignore[attr-defined]
    yield w


def client(w: World) -> TestClient:
    app = FastAPI()
    app.include_router(exports.router, prefix="/api/v1")
    app.dependency_overrides[integrations.validate_api_key] = w.presented  # type: ignore[attr-defined]
    return TestClient(app, raise_server_exceptions=False)


def ask(http: TestClient, fingerprint: str = FINGERPRINT, **params: Any) -> Any:
    query = {"cluster_id": CLUSTER, "project": PROJECT, **params}
    return http.get(f"/api/v1/integrations/image-exports/{fingerprint}", params=query, headers=HEADERS)


# ── the vocabulary ─────────────────────────────────────────────────────────────────────────


def test_image_export_is_a_described_guest_power_no_key_inherits() -> None:
    assert "image.export" in CAPABILITIES and CAPABILITIES["image.export"]
    assert "image.export" in GUEST_ACCESS_CAPABILITIES
    assert "image.export" in ELEVATED_CAPABILITIES and ELEVATED_REASONS["image.export"]
    assert all("image.export" not in seeded for seeded in APP_TYPE_CAPABILITIES.values()), "never seeded"


def test_the_raw_proxy_export_still_costs_instance_files() -> None:
    """Holding image.export never opens the raw proxy's own export path."""
    assert guest_data_capability_for(f"/1.0/images/{FINGERPRINT}/export", "GET", None) == "instance.files"


# ── a granted key ──────────────────────────────────────────────────────────────────────────


def test_a_granted_key_receives_the_image_whole_and_its_hash_is_the_fingerprint(world: World) -> None:
    response = ask(client(world))

    assert response.status_code == 200, response.text
    assert response.content == IMAGE
    assert hashlib.sha256(response.content).hexdigest() == FINGERPRINT
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-length"] == str(len(IMAGE))
    assert response.headers["x-image-fingerprint"] == FINGERPRINT
    assert response.headers["x-image-type"] == "virtual-machine"
    assert response.headers["x-image-architecture"] == "x86_64"
    assert response.headers["cache-control"] == "no-store"
    assert all(stream.closed for stream in world.streams), "the cluster stream is released"
    assert exports._active == 0, "the slot is released"

    [record] = world.actions()
    assert record["result"] == "success" and record["key_id"] == KEY_ID and record["target_id"] == FINGERPRINT
    assert record["details"]["bytes"] == len(IMAGE)
    assert (record["target_organization_id"], record["cluster_id"], record["project"]) == (7, CLUSTER, PROJECT)


def test_a_wildcard_project_grant_reaches_the_project(world: World) -> None:
    world.key = make_key(projects=("*",))
    assert ask(client(world)).status_code == 200


@pytest.mark.parametrize(
    "key, status, says",
    [
        (make_key(capabilities=None), 403, "image.export"),
        (make_key(capabilities=("inventory.read", "lxd.proxy", "instance.files", "storage.upload")), 403, "image.export"),
        (make_key(projects=("tenant-b",)), 403, "project"),
        (make_key(permissions=("read",)), 403, "requires write"),
        (make_key(cluster_permissions=[{"cluster_id": "lab-2", "permissions": ["read", "write"], "projects": ["*"]}]), 403, "cluster"),
        (make_key(**{PURCHASE_CLUSTERS: {CLUSTER: READ_ONLY}}), 403, "purchase_read_only"),
        (make_key(is_revoked=True), 401, "revoked"),
        (make_key(is_active=False), 401, ""),
    ],
    ids=["legacy", "no-capability", "other-project", "read-grant", "other-cluster", "retention", "revoked", "inactive"],
)
def test_a_key_that_may_not_export_is_refused_before_the_cluster(world: World, key, status, says) -> None:
    world.key = key
    response = ask(client(world))
    assert response.status_code == status, response.text
    assert says in response.text
    assert world.requests == [], "nothing was asked of the cluster"
    assert all(r["result"] == "failure" for r in world.actions())


def test_a_refused_capability_is_audited_with_where_it_pointed(world: World) -> None:
    world.key = make_key(capabilities=("inventory.read",))
    assert ask(client(world)).status_code == 403
    [record] = world.actions()
    assert record["result"] == "failure" and record["target_id"] == FINGERPRINT and record["cluster_id"] == CLUSTER


def test_a_view_only_default_refuses(world: World) -> None:
    world.view_only_default = True
    assert ask(client(world)).status_code == 403
    assert world.requests == []


@pytest.mark.parametrize("bad", ["../../etc/passwd", "ABCDEF" + FINGERPRINT[6:], FINGERPRINT[:63], FINGERPRINT + "0"])
def test_only_a_full_fingerprint_is_accepted(world: World, bad: str) -> None:
    response = ask(client(world), fingerprint=bad)
    assert response.status_code in (404, 422), response.text
    assert world.requests == []


def test_a_project_name_that_is_not_one_is_refused(world: World) -> None:
    response = ask(client(world), project="tenant-a&recursion=1")
    assert response.status_code == 422
    assert world.requests == []


# ── bounds ─────────────────────────────────────────────────────────────────────────────────


def test_the_hourly_start_budget_fails_closed(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    http = client(world)
    world.budget_store_down = True
    response = ask(http)
    assert response.status_code == 503 and response.json()["detail"]["code"] == "budget_unavailable"
    assert world.requests == []

    world.budget_store_down = False
    monkeypatch.setattr(exports.get_settings(), "image_export_starts_per_key_per_hour", 2)
    assert [ask(http).status_code for _ in range(3)] == [200, 200, 429]


def test_a_worker_relays_only_its_share_of_exports(world: World) -> None:
    exports._active = exports.get_settings().image_export_max_active_per_worker
    try:
        response = ask(client(world))
    finally:
        exports._active = 0
    assert response.status_code == 503 and response.json()["detail"]["code"] == "busy"
    assert response.headers["retry-after"] == str(exports.BUSY_RETRY_SECONDS)
    assert world.requests == []


def test_an_image_over_the_ceiling_is_refused_before_it_streams(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exports.get_settings(), "image_export_max_bytes", len(IMAGE) - 1)
    response = ask(client(world))
    assert response.status_code == 413 and response.json()["detail"]["code"] == "image_too_large"
    assert world.streams == [] and exports._active == 0


def test_a_split_image_is_refused(world: World) -> None:
    world.content_type = "multipart/form-data; boundary=x"
    response = ask(client(world))
    assert response.status_code == 409 and response.json()["detail"]["code"] == "split_image"
    assert all(stream.closed for stream in world.streams) and exports._active == 0


def test_an_unknown_image_is_404(world: World) -> None:
    response = ask(client(world), fingerprint="0" * 64)
    assert response.status_code == 404 and response.json()["detail"]["code"] == "image_not_found"
    assert exports._active == 0
    assert world.actions()[-1]["result"] == "failure"


def test_a_dead_cluster_is_503_and_releases_the_slot(world: World) -> None:
    world.cluster_down = True
    response = ask(client(world))
    assert response.status_code == 503 and response.json()["detail"]["code"] == "cluster_unreachable"
    assert exports._active == 0
    assert world.actions()[-1]["result"] == "failure"


def test_a_stream_that_breaks_ends_short_and_is_audited_as_a_failure(world: World) -> None:
    world.fail_after = 2 * exports.CHUNK_BYTES
    with pytest.raises(Exception):
        # The headers already left: the client sees a body shorter than Content-Length.
        with client(world).stream("GET", f"/api/v1/integrations/image-exports/{FINGERPRINT}",
                                  params={"cluster_id": CLUSTER, "project": PROJECT}, headers=HEADERS) as response:
            received = b"".join(response.iter_bytes())
            assert len(received) < len(IMAGE)
            raise RuntimeError("short body")
    assert exports._active == 0
    record = world.actions()[-1]
    assert record["result"] == "failure" and "stream failed" in record["error_message"]
    assert record["details"]["bytes"] == 2 * exports.CHUNK_BYTES
    assert all(stream.closed for stream in world.streams)
