"""Keeps a cut download from looking like a finished one.

important: this must be the outermost middleware. `BaseHTTPMiddleware` sends the terminal chunk
when the inner app stops and re-raises only afterwards, so without this layer a chunked archive cut
mid-stream (ex; its guest died) ends as a normal response and the browser saves a truncated file as
a successful download.

A stream that knows it was cut marks its scope, this layer swallows the clean end, and the exception
that follows makes uvicorn close the connection with no terminal chunk, which every HTTP client
reads as a failed transfer. A sized response is already protected by its Content-Length.

A long download can also ask for a send deadline (`set_send_deadline`): a body chunk the client
does not take in time ends the response here. It has to be the outermost layer for that too. The
server's send waits on the client with no deadline of its own, and every BaseHTTPMiddleware layer
holds a chunk on the way, so a deadline further in would end the stream but leave this stack
waiting on the stalled client for good.

Every deliberate cut leaves here as `DeliberateStreamCut`. uvicorn logs any exception from the app
at ERROR with a traceback, so this layer writes one INFO line instead and a filter on uvicorn's
logger (core/logging_config.py) drops the traceback for this class only. A failure that nobody
marked still leaves as itself and is still logged as a crash.
"""

import logging
from typing import Any, MutableMapping, Optional

import anyio

from starlette.types import ASGIApp, Message, Receive, Scope, Send

_CUT = "orcastra.stream_cut"
_DEADLINE = "orcastra.send_deadline"
_STALLED = "orcastra.send_stalled"

logger = logging.getLogger(__name__)


class DeliberateStreamCut(ConnectionAbortedError):
    """A response the app ended on purpose. Raised to close the connection, never logged as a crash."""


def mark_cut(scope: MutableMapping[str, Any]) -> None:
    scope[_CUT] = True


def set_send_deadline(scope: MutableMapping[str, Any], seconds: float) -> None:
    """Each body chunk of this response must reach the client within `seconds`."""
    scope[_DEADLINE] = seconds


def send_stalled(scope: MutableMapping[str, Any]) -> bool:
    """Whether this response ended because the client stopped taking its body."""
    return bool(scope.get(_STALLED))


class StreamCutMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def guarded_send(message: Message) -> None:
            if message["type"] == "http.response.body" and scope.get(_CUT):
                if not message.get("more_body", False):
                    return
            deadline: Optional[float] = scope.get(_DEADLINE) if message["type"] == "http.response.body" else None
            if deadline is None:
                await send(message)
                return
            try:
                with anyio.fail_after(deadline):
                    await send(message)
            except TimeoutError:
                scope[_STALLED] = True
                scope[_CUT] = True
                raise

        try:
            await self.app(scope, receive, guarded_send)
        except Exception as exc:
            if not scope.get(_CUT):
                raise
            raise self._cut(scope, type(exc).__name__) from exc
        # A marked stream that returned must still not end cleanly, or the server is told nothing
        # and holds the connection open for keep-alive.
        if scope.get(_CUT):
            raise self._cut(scope, "ended by the app")

    @staticmethod
    def _cut(scope: Scope, cause: str) -> DeliberateStreamCut:
        why = "the client stopped reading" if scope.get(_STALLED) else cause
        # The path only: a query string can carry a credential, and the cause's own text can carry
        # a cluster address. Who and why is in the route's audit record.
        logger.info("Stream cut on purpose: %s %s (%s)", scope.get("method"), scope.get("path"), why)
        return DeliberateStreamCut(f"stream cut on purpose ({why})")
