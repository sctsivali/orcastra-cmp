"""Stops a request body at the size cap before it is held in memory (core/body_limit.py).

important: this must be the innermost middleware. It answers by raising from `receive`, which FastAPI
passes on as the 413 it is; a BaseHTTPMiddleware between the two would wrap it in an exception group.

The declared length is judged on the first read, not on arrival: only then has a route that streams
its body had the chance to say so, and a body nobody reads is never held anyway.
"""

from typing import Optional

from fastapi import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core import body_limit
from app.core.units import format_size


def _declared_length(scope: Scope) -> Optional[int]:
    for name, value in scope.get("headers") or ():
        # The length check keeps a header of digits from costing a conversion of any size.
        if name == b"content-length":
            return int(value) if value.isdigit() and len(value) < 20 else None
    return None


def _too_large(limit: int) -> HTTPException:
    return HTTPException(
        status_code=413, detail=f"This request is larger than {format_size(limit)}, the most this server accepts.",
    )


class RequestBodyLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = body_limit.request_body_limit()
        declared = _declared_length(scope)
        held = 0

        async def bounded() -> Message:
            nonlocal held
            if body_limit.has_its_own_limit(scope):
                return await receive()
            if held == 0 and declared is not None and declared > limit:
                raise _too_large(limit)
            message = await receive()
            if message["type"] == "http.request":
                held += len(message.get("body") or b"")
                if held > limit:
                    raise _too_large(limit)
            return message

        await self.app(scope, bounded, send)
