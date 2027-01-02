"""Keeps a redirect to this server on the scheme the caller used.

TLS ends in front of the backend, so the address Starlette builds for a path with a slash too many
starts with http. A client that follows it repeats its headers, an API key secret among them, without
encryption. A path alone is resolved against the address the caller opened.
"""

from starlette.datastructures import URL, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_REDIRECTS = frozenset({301, 302, 303, 307, 308})


class RelativeRedirectMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def relative(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] in _REDIRECTS:
                headers = MutableHeaders(scope=message)
                own = URL(scope=scope)
                here = f"{own.scheme}://{own.netloc}"
                path = headers.get("location", "").removeprefix(here)
                # important: "//host" and "/\\host" name another host to a browser.
                if path != headers.get("location") and path.startswith("/") and path[1:2] not in ("/", "\\"):
                    headers["location"] = path
            await send(message)

        await self.app(scope, receive, relative)
