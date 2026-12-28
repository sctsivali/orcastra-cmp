"""A key downloads a private image whole only when it was granted `image.export`.

Driven through the real route with the real gate: the capability is explicit-only, the grant must
reach `write` on the cluster for the project, a start spends an hourly budget that fails closed,
a worker relays a bounded number of streams at once, only unified images stream, and every start,
refusal and finished stream lands in the audit trail with the bytes it carried.
"""

from __future__ import annotations

import hashlib
import os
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
    # False: the cluster ignores Range and answers 200 with the whole image, as one behind an old proxy would.
    cluster_ranges: bool = True
    # What the cluster claims to send for a range, when it is not what was asked.
    wrong_range: Optional[str] = None
    budget_store_down: bool = False
    view_only_default: bool = False
    cluster_down: bool = False
    reported_size: Optional[int] = None
    lease_store_down: bool = False
    leases: Dict[str, List[str]] = field(default_factory=dict)
    revoked: bool = False
    key_now: List[Optional[Dict[str, Any]]] = field(default_factory=list)
    lease_kept: bool = True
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
                "fingerprint": FINGERPRINT, "type": self.world.image_type,
                "size": self.world.reported_size if self.world.reported_size is not None else len(self.world.image),
                "architecture": "x86_64",
            }})
        if bare == f"{image_path}/export":
            assert kwargs.get("stream") is True, "an export is never buffered whole"
            wanted = (kwargs.get("headers") or {}).get("Range")
            status, body = 200, self.world.image
            headers = {"Content-Type": self.world.content_type}
            if wanted and self.world.cluster_ranges:
                start = int(wanted.removeprefix("bytes=").removesuffix("-"))
                if start >= len(self.world.image):
                    return _Response(416, headers={"Content-Range": f"bytes */{len(self.world.image)}"})
                status, body = 206, self.world.image[start:]
                headers["Content-Range"] = self.world.wrong_range or f"bytes {start}-{len(self.world.image) - 1}/{len(self.world.image)}"
            headers["Content-Length"] = str(len(body))
            stream = _Response(status, body=body, fail_after=self.world.fail_after, headers=headers)
            self.world.streams.append(stream)
            return stream
        return _Response(404, json_body={"error": "not found"})


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    w = World()

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    async def view_only(api_key: Dict[str, Any], cluster_id: str, projects: List[str], **_: Any) -> None:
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

    def take_lease(key_id: str, lease_id: str) -> Optional[bool]:
        if w.lease_store_down:
            return None
        held = w.leases.setdefault(key_id, [])
        if len(held) >= exports.get_settings().image_export_max_active_per_key:
            return False
        held.append(lease_id)
        return True

    def drop_lease(key_id: str, lease_id: str) -> None:
        if lease_id in w.leases.get(key_id, []):
            w.leases[key_id].remove(lease_id)

    monkeypatch.setattr(integrations, "_is_revoked_elsewhere", lambda _key_id: w.revoked)
    monkeypatch.setattr(exports, "_take_lease", take_lease)
    monkeypatch.setattr(exports, "_renew_lease", lambda key_id, lease_id: w.lease_kept)

    def key_now(_key_id: str) -> Optional[Dict[str, Any]]:
        # Each checkpoint reads the key again; the list scripts what Vault answers, then the key as issued.
        return w.key_now.pop(0) if w.key_now else dict(w.key or {})

    monkeypatch.setattr(exports, "_key_now", key_now)

    async def as_it_stands(metadata: Dict[str, Any]) -> Dict[str, Any]:
        return metadata

    monkeypatch.setattr(integrations, "key_as_it_may_act_now", as_it_stands)
    monkeypatch.setattr(exports, "_drop_lease", drop_lease)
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


def ask(http: TestClient, fingerprint: str = FINGERPRINT, range_header: Optional[str] = None, **params: Any) -> Any:
    query = {"cluster_id": CLUSTER, "project": PROJECT, **params}
    return http.get(f"/api/v1/integrations/image-exports/{fingerprint}", params=query, headers={**HEADERS, **({"Range": range_header} if range_header else {})})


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


# ── picking up a download part-way ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("start", [1, len(IMAGE) // 2, len(IMAGE) - 1])
def test_a_range_sends_the_rest_of_the_image(world: World, start: int) -> None:
    response = ask(client(world), range_header=f"bytes={start}-")
    assert response.status_code == 206, response.text
    assert IMAGE[:start] + response.content == IMAGE
    assert response.headers["content-range"] == f"bytes {start}-{len(IMAGE) - 1}/{len(IMAGE)}"
    assert response.headers["content-length"] == str(len(IMAGE) - start)
    assert response.headers["x-image-fingerprint"] == FINGERPRINT
    [record] = world.actions()
    assert record["result"] == "success" and record["details"]["bytes"] == len(IMAGE) - start
    assert record["details"]["start"] == start, "the trail says which part left"
    assert exports._active == 0 and all(stream.closed for stream in world.streams)


def test_a_whole_answer_says_ranges_are_welcome(world: World) -> None:
    response = ask(client(world))
    assert response.status_code == 200 and response.headers["accept-ranges"] == "bytes"
    assert "content-range" not in response.headers


def test_a_range_from_the_first_byte_is_the_whole_image(world: World) -> None:
    response = ask(client(world), range_header="bytes=0-")
    assert response.status_code == 200 and response.content == IMAGE


def test_a_cluster_without_ranges_answers_the_whole_image(world: World) -> None:
    """200 tells the caller to drop the part it has. A 206 with the wrong bytes would corrupt it."""
    world.cluster_ranges = False
    response = ask(client(world), range_header="bytes=1000-")
    assert response.status_code == 200 and response.content == IMAGE


def test_a_cluster_that_sends_another_part_is_refused(world: World) -> None:
    world.wrong_range = f"bytes 5-{len(IMAGE) - 1}/{len(IMAGE)}"
    response = ask(client(world), range_header="bytes=1000-")
    assert response.status_code == 502 and response.json()["detail"]["code"] == "cluster_refused"
    assert exports._active == 0 and all(stream.closed for stream in world.streams)


@pytest.mark.parametrize("bad", ["bytes=-500", "bytes=0-10", "bytes=5-10", "bytes=1-,5-", "bytes=x-", "items=5-", "bytes=" + "9" * 40 + "-"])
def test_only_one_open_ended_range_is_accepted(world: World, bad: str) -> None:
    response = ask(client(world), range_header=bad)
    assert response.status_code == 416, response.text
    assert response.json()["detail"]["code"] == "range_not_supported"
    assert world.requests == [] and exports._active == 0


def test_a_range_past_the_end_is_416_with_the_size(world: World) -> None:
    response = ask(client(world), range_header=f"bytes={len(IMAGE)}-")
    assert response.status_code == 416 and response.json()["detail"]["code"] == "range_past_end"
    assert response.headers["content-range"] == f"bytes */{len(IMAGE)}"
    assert exports._active == 0


def test_a_range_costs_what_a_whole_export_costs(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The gates do not care which part is asked for: the capability, and one start of the hourly budget."""
    monkeypatch.setattr(exports.get_settings(), "image_export_starts_per_key_per_hour", 1)
    http = client(world)
    assert [ask(http, range_header="bytes=10-").status_code for _ in range(2)] == [206, 429]
    world.key = make_key(capabilities=("inventory.read",))
    assert ask(http, range_header="bytes=10-").status_code == 403


# ── a caller that goes away ────────────────────────────────────────────────────────────────


def assert_cut_on_purpose(w: World) -> None:
    """The stream ended on purpose: the server gets one quiet exception, which closes the connection
    without a terminal chunk and is never logged as a crash."""
    import logging

    from app.core.logging_config import install_query_secret_filter
    from app.middleware.stream_cut import DeliberateStreamCut

    raised = w.raised  # type: ignore[attr-defined]
    assert isinstance(raised, DeliberateStreamCut), repr(raised)
    levels = [r.levelno for r in w.cut_logs]  # type: ignore[attr-defined]
    assert levels == [logging.INFO], f"an expected end is one INFO line, got {levels}"
    install_query_secret_filter()
    server_log = logging.getLogger("uvicorn.error")
    record = server_log.makeRecord(
        server_log.name, logging.ERROR, __file__, 0, "Exception in ASGI application\n", (),
        (type(raised), raised, raised.__traceback__),
    )
    assert server_log.filter(record) is False, "a deliberate cut is not logged as a crash"


def _drive(w: World, spec_version: str, *, disconnect_after: Optional[int] = None,
           send_fails_after: Optional[int] = None, accept_encoding: Optional[str] = None) -> List[Dict[str, Any]]:
    """One export through the raw ASGI interface, as uvicorn calls it, cut short by the caller."""
    import asyncio
    from urllib.parse import urlencode

    from starlette.middleware.base import BaseHTTPMiddleware

    from app.middleware.stream_cut import StreamCutMiddleware

    class _Pass(BaseHTTPMiddleware):
        async def dispatch(self, request: Any, call_next: Any) -> Any:
            return await call_next(request)

    inner = FastAPI()
    inner.include_router(exports.router, prefix="/api/v1")
    inner.dependency_overrides[integrations.validate_api_key] = w.presented  # type: ignore[attr-defined]
    # As main.py layers it: every middleware a BaseHTTPMiddleware, the stream-cut guard outermost.
    app: Any = StreamCutMiddleware(_Pass(_Pass(inner)))
    sent: List[Dict[str, Any]] = []
    headers = [(b"host", b"testserver")] + [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()]
    if accept_encoding:
        headers.append((b"accept-encoding", accept_encoding.encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": spec_version}, "http_version": "1.1",
        "method": "GET", "scheme": "http", "root_path": "",
        "path": f"/api/v1/integrations/image-exports/{FINGERPRINT}",
        "raw_path": f"/api/v1/integrations/image-exports/{FINGERPRINT}".encode(),
        "query_string": urlencode({"cluster_id": CLUSTER, "project": PROJECT}).encode(),
        "headers": headers, "client": ("203.0.113.9", 50000), "server": ("testserver", 80),
    }

    async def main() -> None:
        cut = asyncio.Event()
        asked = False

        async def receive() -> Dict[str, Any]:
            nonlocal asked
            if not asked:
                asked = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await cut.wait()
            return {"type": "http.disconnect"}

        async def send(message: Dict[str, Any]) -> None:
            bodies = [m for m in sent if m["type"] == "http.response.body"]
            if message["type"] == "http.response.body" and send_fails_after is not None and len(bodies) >= send_fails_after:
                raise OSError("connection reset by peer")
            sent.append(message)
            if message["type"] == "http.response.body" and disconnect_after is not None and len(bodies) + 1 >= disconnect_after:
                cut.set()
            await asyncio.sleep(0.02)

        import logging

        w.raised = None  # type: ignore[attr-defined]
        w.cut_logs = []  # type: ignore[attr-defined]

        class _Keep(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                w.cut_logs.append(record)  # type: ignore[attr-defined]

        keep, guard_log = _Keep(), logging.getLogger("app.middleware.stream_cut")
        guard_log.addHandler(keep)
        level, guard_log.level = guard_log.level, logging.INFO
        try:
            await app(scope, receive, send)
        except Exception as exc:  # noqa: BLE001 - a ClientDisconnect is how the 2.4 path ends
            w.raised = exc  # type: ignore[attr-defined]
        finally:
            guard_log.removeHandler(keep)
            guard_log.level = level
        for _ in range(50):  # let a scheduled close or finaliser run
            await asyncio.sleep(0.01)

    asyncio.run(main())
    return sent


@pytest.mark.parametrize("spec_version, cut", [
    ("2.3", {"disconnect_after": 1}),   # uvicorn's HTTP: Starlette cancels the stream on http.disconnect
    ("2.4", {"send_fails_after": 1}),   # a send that fails: Starlette abandons the stream
])
def test_a_caller_that_goes_away_frees_the_slot_and_is_audited(world: World, spec_version: str, cut: Dict[str, int]) -> None:
    sent = _drive(world, spec_version, **cut)

    bodies = [m for m in sent if m["type"] == "http.response.body"]
    assert 0 < sum(len(m.get("body", b"")) for m in bodies) < len(IMAGE), "cut mid-stream"
    assert exports._active == 0, "the slot is free for the next export"
    record = world.actions()[-1]
    assert record["result"] == "failure", record
    assert "went away" in record["error_message"]
    assert 0 < record["details"]["bytes"] < len(IMAGE)
    assert all(stream.closed for stream in world.streams), "the cluster stream is closed"
    assert_cut_on_purpose(world)


def test_a_finished_export_is_audited_once(world: World) -> None:
    _drive(world, "2.3")
    assert exports._active == 0
    [record] = world.actions()
    assert record["result"] == "success" and record["details"]["bytes"] == len(IMAGE)
    assert world.raised is None  # type: ignore[attr-defined]


def test_an_image_in_a_project_that_shares_the_default_store_needs_default(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A project without features.images reads `default`'s image store, where other parties publish."""
    landed: List[List[str]] = []

    async def view_only(api_key: Dict[str, Any], cluster_id: str, projects: List[str], **kw: Any) -> None:
        lands_in = kw.get("lands_in")
        assert lands_in is not None, "the export says where it reads from"
        where = list(await lands_in())
        landed.append(where)
        if "default" in where:
            raise HTTPException(status_code=403, detail="default is view only for this key")

    async def store(cluster_id: str, project: str) -> List[str]:
        return ["default"]

    monkeypatch.setattr(key_default_view_only, "refuse_key_default_operation", view_only)
    monkeypatch.setattr(exports, "_image_store_project", store)
    response = ask(client(world))
    assert response.status_code == 403
    assert landed == [["default"]]
    assert world.streams == [] and exports._active == 0


def test_the_backend_does_not_compress_a_disk_image() -> None:
    from app.main import app as main_app

    [gzip] = [m for m in main_app.user_middleware if m.cls.__name__ == "GZipMiddleware"]
    excluded = gzip.kwargs.get("exclude_content_types") or ()
    assert "application/octet-stream" in excluded


# ── one key's share, a reader that stops, a key revoked mid-stream ────────────────────────


def test_a_key_holds_only_its_share_of_exports_across_workers(world: World) -> None:
    world.leases[KEY_ID] = ["held-by-the-other-worker"] * exports.get_settings().image_export_max_active_per_key
    response = ask(client(world))
    assert response.status_code == 429 and response.json()["detail"]["code"] == "key_busy"
    assert response.headers["retry-after"] == str(exports.BUSY_RETRY_SECONDS)
    assert world.requests == [] and exports._active == 0
    assert world.actions()[-1]["result"] == "failure"


def test_the_key_share_fails_closed_without_its_store(world: World) -> None:
    world.lease_store_down = True
    response = ask(client(world))
    assert response.status_code == 503 and response.json()["detail"]["code"] == "budget_unavailable"
    assert world.requests == [] and exports._active == 0


@pytest.mark.parametrize("cut", [None, {"disconnect_after": 1}])
def test_the_key_share_is_given_back_however_the_export_ends(world: World, cut: Optional[Dict[str, int]]) -> None:
    _drive(world, "2.3", **(cut or {}))
    assert world.leases.get(KEY_ID) == [] and exports._active == 0


def test_a_caller_that_stops_reading_is_cut_off(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.setattr(exports.get_settings(), "image_export_send_timeout_seconds", 0.05)
    real_drive = _drive

    def stalled(w: World) -> List[Dict[str, Any]]:
        # Every body send takes longer than the timeout: the caller is not reading.
        original = asyncio.sleep

        async def slow_sleep(delay: float, *a: Any, **kw: Any) -> Any:
            return await original(0.2 if delay == 0.02 else delay, *a, **kw)

        monkeypatch.setattr(asyncio, "sleep", slow_sleep)
        try:
            return real_drive(w, "2.3")
        finally:
            monkeypatch.setattr(asyncio, "sleep", original)

    stalled(world)
    record = world.actions()[-1]
    assert record["result"] == "failure" and "stopped reading" in record["error_message"]
    assert_cut_on_purpose(world)
    assert record["details"]["bytes"] < len(IMAGE)
    assert exports._active == 0 and world.leases.get(KEY_ID) == []


def test_a_key_revoked_mid_export_is_cut_off(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exports, "CHECKPOINT_SECONDS", 0)
    world.key_now = [make_key(), make_key(is_revoked=True)]
    _drive(world, "2.3")
    record = world.actions()[-1]
    assert record["result"] == "failure" and "revoked" in record["error_message"]
    assert_cut_on_purpose(world)
    assert 0 < record["details"]["bytes"] < len(IMAGE)
    assert exports._active == 0


def test_bytes_past_the_ceiling_stop_the_export_whatever_the_cluster_said(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.reported_size = 1024  # the record understates the image
    monkeypatch.setattr(exports.get_settings(), "image_export_max_bytes", 2 * exports.CHUNK_BYTES)
    _drive(world, "2.3")
    record = world.actions()[-1]
    assert record["result"] == "failure" and "ceiling" in record["error_message"]
    assert_cut_on_purpose(world)
    assert record["details"]["bytes"] <= 3 * exports.CHUNK_BYTES


@pytest.mark.skipif(not os.environ.get("IMAGE_EXPORT_TEST_REDIS_URL"), reason="IMAGE_EXPORT_TEST_REDIS_URL is not set")
def test_the_key_share_holds_on_a_real_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Lua share against Redis itself: the limit, giving back, and a dead worker's lapse."""
    import time as _time

    import redis

    client = redis.Redis.from_url(os.environ["IMAGE_EXPORT_TEST_REDIS_URL"])
    monkeypatch.setattr(exports, "_redis", lambda: client)
    monkeypatch.setattr(exports.get_settings(), "image_export_max_active_per_key", 1)
    key = "oak_share_test"
    client.delete(exports._lease_bucket(key))
    try:
        assert exports._take_lease(key, "a") is True
        assert exports._take_lease(key, "b") is False, "one at a time for this key"
        assert exports._take_lease("oak_other", "c") is True, "another key has its own share"
        exports._drop_lease(key, "a")
        assert exports._take_lease(key, "b") is True
        # A worker that died holding "b": its lease lapses once its expiry passes.
        client.zadd(exports._lease_bucket(key), {"b": _time.time() - 1})
        assert exports._take_lease(key, "d") is True
        exports._renew_lease(key, "d")
        assert client.zscore(exports._lease_bucket(key), "d") > _time.time() + exports._lease_seconds() - 5
        assert 0 < client.ttl(exports._lease_bucket(key)) <= 2 * exports._lease_seconds()
    finally:
        client.delete(exports._lease_bucket(key), exports._lease_bucket("oak_other"))


def test_a_key_that_loses_its_grant_mid_export_is_cut_off(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exports, "CHECKPOINT_SECONDS", 0)
    world.key_now = [make_key(), make_key(permissions=("read",))]
    _drive(world, "2.3")
    record = world.actions()[-1]
    assert record["result"] == "failure" and "no longer" in record["error_message"]
    assert_cut_on_purpose(world)
    assert exports._active == 0


def test_an_edit_that_keeps_the_grant_does_not_cut_the_export(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Any key change drops a tombstone; only a key that may no longer export is cut."""
    monkeypatch.setattr(exports, "CHECKPOINT_SECONDS", 0)
    world.revoked = True  # the cache tombstone a permission edit leaves
    _drive(world, "2.3")
    assert world.actions()[-1]["result"] == "success"


def test_an_unreadable_key_record_does_not_cut_a_running_export(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exports, "CHECKPOINT_SECONDS", 0)
    world.key_now = [None, None, None, None, None]
    _drive(world, "2.3")
    assert world.actions()[-1]["result"] == "success"


def test_an_export_whose_share_lapsed_stops(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exports, "CHECKPOINT_SECONDS", 0)
    world.lease_kept = False
    _drive(world, "2.3")
    record = world.actions()[-1]
    assert record["result"] == "failure" and "share" in record["error_message"]
    assert_cut_on_purpose(world)


def test_the_lease_outlives_every_wait_inside_an_export() -> None:
    s = exports.get_settings()
    assert exports._lease_seconds() > exports.CHECKPOINT_SECONDS + s.image_export_send_timeout_seconds + s.image_export_read_timeout_seconds


def test_a_busy_key_does_not_spend_its_hourly_budget(world: World) -> None:
    world.leases[KEY_ID] = ["held"] * exports.get_settings().image_export_max_active_per_key
    assert ask(client(world)).status_code == 429
    assert world.counters == {}, "a refused start is not a start"


def test_a_caller_gone_before_the_last_message_is_not_a_success(world: World) -> None:
    chunks = -(-len(IMAGE) // exports.CHUNK_BYTES)
    _drive(world, "2.4", send_fails_after=chunks)  # every byte sent, the closing message fails
    record = world.actions()[-1]
    assert record["result"] == "failure" and "went away" in record["error_message"]
    assert_cut_on_purpose(world)


def test_a_stalled_caller_unwinds_the_whole_stack(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The deadline sits on the server's send, outermost, so no middleware task is left waiting."""
    import asyncio

    monkeypatch.setattr(exports.get_settings(), "image_export_send_timeout_seconds", 0.05)
    original = asyncio.sleep

    async def slow_sleep(delay: float, *a: Any, **kw: Any) -> Any:
        return await original(0.3 if delay == 0.02 else delay, *a, **kw)

    monkeypatch.setattr(asyncio, "sleep", slow_sleep)
    _drive(world, "2.3")
    monkeypatch.setattr(asyncio, "sleep", original)
    record = world.actions()[-1]
    assert record["result"] == "failure" and "stopped reading" in record["error_message"]
    assert_cut_on_purpose(world)
    assert exports._active == 0 and world.leases.get(KEY_ID) == []


def test_an_export_reconnects_a_cluster_whose_pooled_client_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """After a restart with Vault sealed, the pool holds no client until something reconnects; an
    export must reconnect as the other cluster routes do, not answer 503 for a healthy cluster."""
    from types import SimpleNamespace

    reconnected = SimpleNamespace(api=SimpleNamespace(_api_endpoint="https://lxd.test:8443/1.0", session="session"))

    class Service:
        connection_manager = SimpleNamespace(get_client=lambda _cluster: None)

        def get_client_with_reconnect(self, cluster_id: str) -> Any:
            assert cluster_id == CLUSTER
            return reconnected

    monkeypatch.setattr(exports, "get_lxd_service", lambda: Service())
    assert exports._cluster_session(CLUSTER) == ("https://lxd.test:8443/1.0", "session")
