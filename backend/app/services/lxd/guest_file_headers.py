"""The file API's metadata headers, in the names LXD and Incus each use.

LXD answers a file GET with `X-LXD-type`, `X-LXD-uid`, `X-LXD-gid` and `X-LXD-mode`, and reads the
same names on a write. Incus renamed every one to `X-Incus-*`. A reader that knows only one prefix
sees no type at all on the other daemon, which is how a directory listing once came back as a
file's content.
"""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

_PREFIXES = ("X-LXD-", "X-Incus-")


def _lookup(headers: Optional[Mapping[str, Any]], field: str) -> Optional[str]:
    if not headers:
        return None
    wanted = {f"{prefix}{field}".lower() for prefix in _PREFIXES}
    for name, value in headers.items():
        if str(name).lower() in wanted and value not in (None, ""):
            return str(value)
    return None


def entry_type(headers: Optional[Mapping[str, Any]]) -> Optional[str]:
    """`file`, `directory` or `symlink` as the daemon named it, or None when it named nothing.

    important: None is not "file". A daemon that did not say what it found has not said it is a
    regular file, so callers refuse it.
    """
    return _lookup(headers, "type")


def ownership(headers: Optional[Mapping[str, Any]]) -> Dict[str, Optional[str]]:
    """uid, gid and mode as the daemon reported them, from whichever prefix it used."""
    return {field: _lookup(headers, field) for field in ("uid", "gid", "mode")}


def write_headers(**fields: Optional[str]) -> Dict[str, str]:
    """Request headers naming `fields` (mode, uid, gid) for both daemons.

    Each daemon reads its own prefix and ignores the other's, so one request means the same thing
    on either without asking the cluster which it is first.
    """
    headers: Dict[str, str] = {}
    for field, value in fields.items():
        if value is None:
            continue
        for prefix in _PREFIXES:
            headers[f"{prefix}{field}"] = value
    return headers
