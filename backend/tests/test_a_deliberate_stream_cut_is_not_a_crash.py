"""A stream the app ends on purpose closes the connection quietly; a real crash still logs loudly.

The cut has to reach the server as an exception: that is the only way uvicorn closes a chunked
response without its terminal chunk, so the client sees a failed transfer (see
test_a_cut_stream_never_ends_cleanly.py). uvicorn logs every exception at ERROR as "Exception in
ASGI application" with a traceback, so a revoked key, a stalled reader or a client that left read
in the server log like a crash. The guard now raises one class for every deliberate cut, logs one
INFO line, and a filter on uvicorn's logger drops the traceback for that class only.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

import anyio
import pytest
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.logging_config import install_query_secret_filter
from app.middleware.stream_cut import (
    DeliberateStop,
    DeliberateStreamCut,
    StreamCutMiddleware,
    mark_cut,
    set_send_deadline,
)


class _GuestWentAway(DeliberateStop):
    """A reason the route recorded (its audit row says why)."""


class _Pass(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        return await call_next(request)


def _stack(endpoint):
    app = endpoint
    for _ in range(4):
        app = _Pass(app)
    return StreamCutMiddleware(app)


def _scope() -> Dict[str, Any]:
    return {
        "type": "http", "method": "GET", "path": "/api/v1/integrations/image-exports/abc",
        "headers": [], "query_string": b"secret=do-not-log", "server": ("x", 1), "scheme": "http",
        "http_version": "1.1", "asgi": {"version": "3.0"},
    }


async def _run(app, *, slow_send: float = 0.0) -> Tuple[List[Dict[str, Any]], Optional[BaseException]]:
    sent: List[Dict[str, Any]] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if slow_send and message["type"] == "http.response.body" and message.get("body"):
            await anyio.sleep(slow_send)
        sent.append(message)

    raised: Optional[BaseException] = None
    try:
        await app(_scope(), receive, send)
    except Exception as exc:  # noqa: BLE001 - what comes out is the point
        raised = exc
    return sent, raised


async def _raises_after_marking(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"partial", "more_body": True})
    mark_cut(scope)
    raise _GuestWentAway("guest file ended early at 10.0.0.1:8443")


async def _client_gone_on_send(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"partial", "more_body": True})
    mark_cut(scope)
    from starlette.requests import ClientDisconnect

    raise ClientDisconnect()


async def _crashes_after_marking(scope, receive, send):
    """A route that marks on any failure (the file download does) hitting a real bug."""
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"partial", "more_body": True})
    mark_cut(scope)
    raise KeyError("a real bug")


async def _returns_after_marking(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"partial", "more_body": True})
    mark_cut(scope)


async def _stalls(scope, receive, send):
    set_send_deadline(scope, 0.01)
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"chunk", "more_body": True})
    await send({"type": "http.response.body", "body": b"", "more_body": False})


async def _crashes_unmarked(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"partial", "more_body": True})
    raise RuntimeError("a real bug")


def _ended(sent):
    return any(m["type"] == "http.response.body" and not m.get("more_body", False) for m in sent)


def _server_logs(raised: BaseException) -> bool:
    """Whether uvicorn's own `logger.error(..., exc_info=exc)` would reach a handler."""
    install_query_secret_filter()
    server_log = logging.getLogger("uvicorn.error")
    record = server_log.makeRecord(
        server_log.name, logging.ERROR, __file__, 0, "Exception in ASGI application\n", (),
        (type(raised), raised, raised.__traceback__),
    )
    return server_log.filter(record) is not False


@pytest.mark.parametrize("endpoint, slow", [
    (_raises_after_marking, 0.0),
    (_client_gone_on_send, 0.0),
    (_returns_after_marking, 0.0),
    (_stalls, 0.2),
    (_crashes_after_marking, 0.0),
])
async def test_every_deliberate_cut_reaches_the_server_as_one_quiet_class(endpoint, slow) -> None:
    sent, raised = await _run(_stack(endpoint), slow_send=slow)
    assert not _ended(sent), "still no terminal chunk"
    assert isinstance(raised, DeliberateStreamCut), repr(raised)
    assert isinstance(raised, ConnectionAbortedError), "still an abort to anything that checks"
    assert _server_logs(raised) is False


async def test_the_original_failure_stays_on_the_chain() -> None:
    _sent, raised = await _run(_stack(_raises_after_marking))
    assert isinstance(raised.__cause__, _GuestWentAway)


async def test_a_real_crash_still_logs_with_its_traceback() -> None:
    _sent, raised = await _run(_stack(_crashes_unmarked))
    assert isinstance(raised, RuntimeError) and not isinstance(raised, DeliberateStreamCut)
    assert _server_logs(raised) is True


async def test_a_cut_logs_one_info_line_without_the_query_or_the_cause_text(caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.middleware.stream_cut")
    await _run(_stack(_raises_after_marking))
    lines = [r for r in caplog.records if r.name == "app.middleware.stream_cut"]
    assert len(lines) == 1 and lines[0].levelno == logging.INFO
    message = lines[0].getMessage()
    assert "GET /api/v1/integrations/image-exports/abc" in message
    assert "do-not-log" not in message and "10.0.0.1" not in message
    assert "_GuestWentAway" in message


async def test_a_stalled_reader_is_named_in_the_line(caplog) -> None:
    caplog.set_level(logging.INFO, logger="app.middleware.stream_cut")
    await _run(_stack(_stalls), slow_send=0.2)
    [line] = [r for r in caplog.records if r.name == "app.middleware.stream_cut"]
    assert "stopped reading" in line.getMessage()


async def test_a_complete_stream_logs_nothing(caplog) -> None:
    async def complete(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"whole", "more_body": False})

    caplog.set_level(logging.INFO, logger="app.middleware.stream_cut")
    sent, raised = await _run(_stack(complete))
    assert _ended(sent) and raised is None
    assert [r for r in caplog.records if r.name == "app.middleware.stream_cut"] == []


def test_the_filter_is_installed_once() -> None:
    from app.core.logging_config import DeliberateCutFilter

    install_query_secret_filter()
    install_query_secret_filter()
    server_log = logging.getLogger("uvicorn.error")
    assert sum(isinstance(f, DeliberateCutFilter) for f in server_log.filters) == 1
    # Before the database-value filter, which would otherwise render the traceback text first.
    kinds = [type(f).__name__ for f in server_log.filters]
    assert kinds.index("DeliberateCutFilter") < kinds.index("DatabaseValueFilter")


@pytest.mark.parametrize("endpoint", [_client_gone_on_send, _returns_after_marking])
async def test_a_client_that_left_is_one_info_line(caplog, endpoint) -> None:
    caplog.set_level(logging.INFO, logger="app.middleware.stream_cut")
    await _run(_stack(endpoint))
    lines = [r for r in caplog.records if r.name == "app.middleware.stream_cut"]
    assert [r.levelno for r in lines] == [logging.INFO]


async def test_an_unexpected_failure_in_a_marked_stream_still_logs_its_traceback(caplog) -> None:
    """The cut still closes the connection quietly at the server, but a bug is not an expected end:
    the guard logs it once at ERROR with the traceback, so alerting still sees it."""
    caplog.set_level(logging.INFO, logger="app.middleware.stream_cut")
    sent, raised = await _run(_stack(_crashes_after_marking))
    assert not _ended(sent) and isinstance(raised, DeliberateStreamCut)
    [line] = [r for r in caplog.records if r.name == "app.middleware.stream_cut"]
    assert line.levelno == logging.ERROR
    assert line.exc_info and isinstance(line.exc_info[1], KeyError)
    assert "do-not-log" not in line.getMessage()


def test_the_file_download_and_the_export_stop_with_a_deliberate_reason() -> None:
    from app.routers import integrations_image_exports as exports
    from app.services.instance_files.guarded_stream import StreamCut

    assert issubclass(StreamCut, DeliberateStop)
    assert issubclass(exports._Stop, DeliberateStop)


async def test_a_send_the_server_could_not_write_is_a_client_that_left(caplog) -> None:
    """Whatever the app raises after the server's own send failed, the client went away."""
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        mark_cut(scope)
        await send({"type": "http.response.body", "body": b"partial", "more_body": True})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def failing_send(message):
        if message["type"] == "http.response.body":
            raise OSError("connection reset by peer")

    caplog.set_level(logging.INFO, logger="app.middleware.stream_cut")
    with pytest.raises(DeliberateStreamCut):
        await _stack(app)(_scope(), receive, failing_send)
    assert [r.levelno for r in caplog.records if r.name == "app.middleware.stream_cut"] == [logging.INFO]
