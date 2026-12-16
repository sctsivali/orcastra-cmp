"""One read of an allow-listed source on one instance: the shared half of the key endpoint and the
administrator's Test button.

`Outcome.ready` is the polling contract: an integration asks again while it is False and stops
when it is True. Everything that cannot become ready by waiting is an HTTPException instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from fastapi import HTTPException

from app.core.units import format_size
from app.services.instance_credentials import parsing, reader
from app.services.instance_credentials.sources import SourceSpec

FILE_MISSING = "file_missing"
FILE_INCOMPLETE = "file_incomplete"
KEYS_MISSING = "keys_missing"
INSTANCE_NOT_RUNNING = "instance_not_running"
GUEST_AGENT_UNAVAILABLE = "guest_agent_unavailable"

_UNREADABLE_MESSAGES: Dict[str, str] = {
    "symlink": "The source's path is a symbolic link in this guest. Only a regular file is read.",
    "not_a_file": "The source's path is not a regular file in this guest.",
    "too_large": "The file is larger than {size}, which no credentials file is.",
    "binary": "The file is not text.",
    "not_utf8": "The file is not UTF-8 text.",
    "not_object": "The JSON file's top level is not an object.",
    "too_deep": "The JSON file is nested too deeply to read.",
    "not_json_number": "The JSON file holds a number this reader refuses.",
    "unknown_format": "The source's format is not one this reader knows.",
}
_VALUE_MESSAGES: Dict[str, str] = {
    "value_too_long": "The value of {key} is longer than {limit} characters.",
    "value_not_printable": "The value of {key} contains control or formatting characters.",
    "value_not_text": "The value of {key} is an object or a list, not text.",
}


@dataclass
class Outcome:
    ready: bool
    reason: Optional[str] = None
    message: str = ""
    fields: Dict[str, str] = field(default_factory=dict)
    missing: List[str] = field(default_factory=list)

    def __repr__(self) -> str:  # never print the values, even in a traceback's locals
        return f"Outcome(ready={self.ready}, reason={self.reason!r}, keys={sorted(self.fields)}, missing={self.missing})"


def unreadable(reason: str, key: Optional[str] = None) -> HTTPException:
    if reason in _VALUE_MESSAGES:
        message = _VALUE_MESSAGES[reason].format(key=key or "a key", limit=parsing.MAX_VALUE_CHARS)
    else:
        message = _UNREADABLE_MESSAGES.get(reason, "The credentials file cannot be read as configured.").format(
            size=format_size(reader.MAX_FILE_BYTES)
        )
    detail: Dict[str, object] = {"code": "source_unreadable", "reason": reason, "message": message}
    if key:
        detail["key"] = key
    return HTTPException(status_code=422, detail=detail)


async def read_source(spec: SourceSpec, cluster_id: str, project: str, instance: str) -> Outcome:
    try:
        found = await reader.read_guest_file(cluster_id, project, instance, spec.path)
    except reader.FileUnreadable as exc:
        raise unreadable(exc.reason) from None

    if found.state == reader.NOT_RUNNING:
        return Outcome(False, INSTANCE_NOT_RUNNING, f"Instance '{instance}' is {found.instance_status.lower()}. Start it, then ask again.")
    if found.state == reader.AGENT_UNAVAILABLE:
        return Outcome(False, GUEST_AGENT_UNAVAILABLE, "The guest is still starting. Ask again shortly.")
    if found.state == reader.ABSENT:
        return Outcome(False, FILE_MISSING, "The app has not written its credentials yet. Ask again shortly.")

    try:
        parsed = parsing.parse(spec.format, found.payload, spec.keys)
    except parsing.Incomplete:
        return Outcome(
            False, FILE_INCOMPLETE,
            f"The credentials file is not complete {spec.format} yet. Ask again shortly.",
        )
    except parsing.Unreadable as exc:
        raise unreadable(exc.reason, exc.key) from None
    if parsed.missing:
        return Outcome(
            False, KEYS_MISSING, "The credentials file does not hold every key yet. Ask again shortly.",
            fields=parsed.fields, missing=parsed.missing,
        )
    return Outcome(True, fields=parsed.fields)
