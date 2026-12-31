"""How large a request body this API holds in memory.

FastAPI reads a JSON body before any dependency runs, the sign-in included, so this is the one limit
a caller without an account meets. `middleware/body_limit.py` enforces it on every route.

A route that streams its body to disk or to a guest checks the caller first and has its own, larger
limit. It says so with `bounds_its_own_body` before it reads.
"""

import math

from starlette.requests import Request

# Above the largest request the dashboard itself sends: the text editor saves up to 2,000,000 bytes,
# and JSON escapes a control character to six.
MAX_BODY_BYTES = 16 * 1024 * 1024
# Room for everything in a file write that is not the file: the envelope around it, and a 4096-byte
# path even if every byte of it is JSON-escaped to six.
ENVELOPE_BYTES = 64 * 1024

_OWN_LIMIT = "orcastra.own_body_limit"


def file_write_body_bytes() -> int:
    """The largest body that carries a guest file: base64 is a third larger than what it encodes.

    Derived from FILE_WRITE_LIMIT rather than restated, so ORCASTRA_FILE_WRITE_LIMIT moves both.
    """
    from app.services.lxd import proxy as lxd_proxy

    return 4 * math.ceil(lxd_proxy.FILE_WRITE_LIMIT / 3) + ENVELOPE_BYTES


def request_body_limit() -> int:
    return max(MAX_BODY_BYTES, file_write_body_bytes())


def bounds_its_own_body(request: Request) -> None:
    """This route holds its body to a limit of its own as the bytes arrive, and never all of it."""
    request.scope[_OWN_LIMIT] = True


def has_its_own_limit(scope: object) -> bool:
    return bool(scope.get(_OWN_LIMIT)) if isinstance(scope, dict) else False
