"""A request to an API-key route that carries no key is answered 401, whatever else is wrong with it.

`validate_api_key` refuses a missing header itself. FastAPI parses a declared JSON body before it
resolves any dependency, so a body that is not JSON at all would still answer a validation 422 ahead
of the key check; the validation handler below gives that request the same 401.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

MISSING_API_KEY_DETAIL = "Missing API key. Send both X-API-Key-ID and X-API-Key-Secret headers."

_needs_key: Dict[int, bool] = {}


def _depends_on(dependant: Any, call: Any, depth: int = 0) -> bool:
    if depth > 16:  # guards against a cycle
        return False
    return any(
        sub.call is call or _depends_on(sub, call, depth + 1)
        for sub in getattr(dependant, "dependencies", ())
    )


def route_needs_key(route: Optional[Any]) -> bool:
    """True when the matched route authenticates through validate_api_key."""
    dependant = getattr(route, "dependant", None)
    if dependant is None:
        return False
    cached = _needs_key.get(id(route))
    if cached is None:
        from app.routers.integrations import validate_api_key

        cached = _needs_key[id(route)] = _depends_on(dependant, validate_api_key)
    return cached


def lacks_api_key(request: Request) -> bool:
    """A key route reached without both key headers (an empty header counts as missing)."""
    if not route_needs_key(request.scope.get("route")):
        return False
    return not request.headers.get("x-api-key-id") or not request.headers.get("x-api-key-secret")


async def key_first_validation_handler(request: Request, exc: RequestValidationError) -> Response:
    if lacks_api_key(request):
        return JSONResponse({"detail": MISSING_API_KEY_DETAIL}, status_code=401)
    return await request_validation_exception_handler(request, exc)
