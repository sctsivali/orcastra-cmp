"""Sizes the transport enforces, in a module of their own.

Separate because the transport (`mount`) and a tool description (`tools_guest`) both need them,
and `mount` imports the server that imports the tools, so either holding them would close an
import circle.
"""

from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE

from app.core.body_limit import file_write_body_bytes

__all__ = ["request_body_limit"]


def request_body_limit() -> int:
    """The largest request body the transport accepts.

    important: the SDK's default is 4 MiB for the whole body, and `lxd_write_file` accepts
    `FILE_WRITE_LIMIT` (4 MiB by default) decoded. Base64 of that is a third larger, so under the
    SDK default the largest documented write would be answered 413 before it reached a tool.
    Never below the SDK's own default.
    """
    return max(DEFAULT_MAX_REQUEST_BODY_SIZE, file_write_body_bytes())
