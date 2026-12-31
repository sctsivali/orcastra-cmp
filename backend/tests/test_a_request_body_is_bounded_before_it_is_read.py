"""A request body stops at a size cap before it is held in memory, whoever sends it.

FastAPI reads a JSON body before any dependency runs, the sign-in included, so a caller without an
account could make the backend hold a body of any size. The routes that stream a body to disk or to
a guest check who is asking first, and keep their own, larger limits.
"""

import base64
import math
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.core import body_limit
from app.core.body_limit import bounds_its_own_body, request_body_limit
from app.main import create_app
from app.middleware.body_limit import RequestBodyLimitMiddleware
from app.models.instance_file_schemas import WriteTextBody
from app.services.branding import validation
from app.services.lxd import proxy as lxd_proxy

CAP = 1000


class Text(BaseModel):
    text: str


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(body_limit, "MAX_BODY_BYTES", CAP)
    monkeypatch.setattr(lxd_proxy, "FILE_WRITE_LIMIT", 0)
    monkeypatch.setattr(body_limit, "ENVELOPE_BYTES", 0)
    app = FastAPI()
    app.state.ran = []
    app.add_middleware(RequestBodyLimitMiddleware)

    @app.post("/json")
    async def as_json(body: Text) -> int:
        app.state.ran.append("json")
        return len(body.text)

    @app.post("/late")
    async def reads_late(request: Request) -> int:
        app.state.ran.append("late")
        return len(await request.body())

    @app.post("/file")
    async def streams(request: Request) -> int:
        bounds_its_own_body(request)
        return sum([len(piece) async for piece in request.stream()])

    @app.post("/unread")
    async def never_reads() -> str:
        return "ok"

    return TestClient(app, raise_server_exceptions=False)


def _json(size: int) -> bytes:
    body = b'{"text":"' + b"x" * (size - 11) + b'"}'
    assert len(body) == size
    return body


def _chunks(body: bytes):
    for start in range(0, len(body), 100):
        yield body[start:start + 100]


HEADERS = {"content-type": "application/json"}


@pytest.mark.parametrize("send", [bytes, _chunks], ids=["declared", "chunked"])
def test_a_body_at_the_cap_is_read_and_one_byte_more_is_not(client, send) -> None:
    fits = client.post("/json", content=send(_json(CAP)), headers=HEADERS)
    over = client.post("/json", content=send(_json(CAP + 1)), headers=HEADERS)

    assert fits.status_code == 200 and fits.json() == CAP - 11
    assert over.status_code == 413
    assert "larger than" in over.json()["detail"]
    assert client.app.state.ran == ["json"]


def test_a_route_that_reads_its_body_itself_is_held_to_it_too(client) -> None:
    assert client.post("/late", content=b"x" * CAP).json() == CAP
    assert client.post("/late", content=b"x" * (CAP + 1)).status_code == 413


def test_a_route_with_its_own_limit_is_left_to_it(client) -> None:
    assert client.post("/file", content=b"x" * (CAP * 5)).json() == CAP * 5


def test_a_body_nobody_reads_is_not_this_layers_business(client) -> None:
    assert client.post("/unread", content=b"x" * (CAP * 5)).status_code == 200


async def _drive(headers: List[tuple], pieces: List[bytes]) -> Dict[str, Any]:
    """The middleware alone, over a client that would go on sending for ever."""
    seen: Dict[str, Any] = {"asked": 0, "held": 0}

    async def receive() -> Dict[str, Any]:
        seen["asked"] += 1
        piece = pieces[min(seen["asked"], len(pieces)) - 1]
        return {"type": "http.request", "body": piece, "more_body": True}

    async def app(_scope: Any, receive: Any, _send: Any) -> None:
        while True:
            seen["held"] += len((await receive())["body"])

    async def send(_message: Any) -> None:
        return None

    try:
        await RequestBodyLimitMiddleware(app)({"type": "http", "headers": headers}, receive, send)
    except Exception as refused:  # noqa: BLE001 - what it raises is the assertion
        seen["status"] = getattr(refused, "status_code", None)
    return seen


async def test_a_body_without_a_length_stops_at_the_cap(monkeypatch) -> None:
    monkeypatch.setattr(body_limit, "request_body_limit", lambda: CAP)
    seen = await _drive([], [b"x" * 300])
    assert seen == {"asked": 4, "held": 900, "status": 413}


async def test_a_declared_length_over_the_cap_is_refused_before_a_byte_is_read(monkeypatch) -> None:
    monkeypatch.setattr(body_limit, "request_body_limit", lambda: CAP)
    for headers in ([(b"content-length", b"1001")], [(b"host", b"example.test"), (b"content-length", b"1001")]):
        assert await _drive(headers, [b"x"]) == {"asked": 0, "held": 0, "status": 413}


@pytest.mark.parametrize("length", [b"", b"abc", b"-5", b"9" * 5000, "²".encode("latin-1")])
async def test_a_length_that_makes_no_sense_is_counted_instead(monkeypatch, length: bytes) -> None:
    """The server in front refuses these; here they must neither crash nor open the cap."""
    monkeypatch.setattr(body_limit, "request_body_limit", lambda: CAP)
    assert (await _drive([(b"content-length", length)], [b"x" * 600]))["status"] == 413


async def test_a_small_declared_length_does_not_buy_a_larger_body(monkeypatch) -> None:
    monkeypatch.setattr(body_limit, "request_body_limit", lambda: CAP)
    seen = await _drive([(b"content-length", b"10")], [b"x" * 600])
    assert seen == {"asked": 2, "held": 600, "status": 413}


async def test_sockets_and_lifespan_pass_untouched() -> None:
    passed: List[Any] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        passed.append((scope["type"], receive, send))

    for kind in ("websocket", "lifespan"):
        await RequestBodyLimitMiddleware(app)({"type": kind}, "receive", "send")
    assert passed == [("websocket", "receive", "send"), ("lifespan", "receive", "send")]


def test_the_cap_holds_every_documented_request() -> None:
    cap = request_body_limit()
    [text] = [rule.max_length for rule in WriteTextBody.model_fields["text"].metadata if hasattr(rule, "max_length")]
    # The text editor's largest file, with every byte escaped to six (a file of control characters).
    assert cap >= text * 6 + body_limit.ENVELOPE_BYTES
    assert cap >= validation.MAX_BODY_BYTES
    assert cap >= 4 * math.ceil(lxd_proxy.FILE_WRITE_LIMIT / 3) + body_limit.ENVELOPE_BYTES


def test_the_cap_is_16_mib_and_grows_only_as_far_as_a_file_needs(monkeypatch) -> None:
    assert body_limit.MAX_BODY_BYTES == 16 * 1024 * 1024 and body_limit.ENVELOPE_BYTES == 64 * 1024
    monkeypatch.setattr(lxd_proxy, "FILE_WRITE_LIMIT", 30 * 1024 * 1024)
    assert request_body_limit() == len(base64.b64encode(b"x" * (30 * 1024 * 1024))) + 64 * 1024


def test_a_larger_file_limit_raises_the_cap_with_it(monkeypatch) -> None:
    monkeypatch.setattr(lxd_proxy, "FILE_WRITE_LIMIT", 64 * 1024 * 1024)
    assert request_body_limit() > 64 * 1024 * 1024 * 4 / 3


async def test_every_route_that_streams_a_body_says_that_it_bounds_it() -> None:
    """One that forgets would refuse its own uploads at the cap."""
    root = Path(body_limit.__file__).parents[1]
    streaming = [path for path in root.rglob("*.py") if re.search(r"\brequest\.stream\(\)", path.read_text())]
    assert streaming
    for path in streaming:
        code = path.read_text()
        assert code.count("bounds_its_own_body(request)") >= len(re.findall(r"^[^`#]*\brequest\.stream\(\)", code, re.M)), path


# ── the real app ──────────────────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def dashboard() -> TestClient:
    return TestClient(create_app(), raise_server_exceptions=False)


@pytest.mark.parametrize("path", ["/api/v1/projects", "/api/v1/integrations/sync", "/api/v1/instances"])
def test_a_caller_without_an_account_cannot_make_it_hold_a_huge_body(dashboard, path: str) -> None:
    answer = dashboard.post(path, content=b"x" * (request_body_limit() + 1), headers=HEADERS)
    assert answer.status_code == 413, answer.text
    assert answer.headers.get("x-request-id"), "the refusal is logged and traceable like any other"
