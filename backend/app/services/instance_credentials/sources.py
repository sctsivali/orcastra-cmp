"""The allow-list behind `instance.credentials`: which guest files a key may read, and which keys.

An administrator adds a source (an id, a guest path, a format and the keys to return). A key names
the id; the path never comes from the caller, so an arbitrary file is out of reach by construction.

Validation lives here, once, and both the Settings API and the read path call it: a row that would
fail it now (written before a rule tightened) is refused at read time instead of being trusted.
"""

from __future__ import annotations

import logging
import posixpath
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.credential_source_models import CREDENTIAL_SOURCE_FORMATS, CredentialSource
from app.services.activity_logger import get_activity_logger

logger = logging.getLogger(__name__)

MAX_SOURCES = 50
MAX_KEYS = 20
MAX_PATH_BYTES = 1024
LABEL_MAX = 100
DESCRIPTION_MAX = 500

# `\Z` here so a trailing newline cannot pass; the request models use the `$` spelling, which
# pydantic's Rust engine reads as end of text.
SOURCE_ID_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,62}$"
SOURCE_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]{0,62}\Z")
_ENV_KEY_RE = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_SEGMENT_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_JSON_DEPTH = 6

# Pseudo filesystems: reading them reports kernel or device state, and a device such as
# /dev/random or a FIFO-like node can block. No application writes its credentials there.
_REFUSED_ROOTS = ("/proc", "/sys", "/dev")

# Unicode categories refused in operator-entered text: controls, format characters (bidi,
# zero-width), line and paragraph separators, surrogates and private use.
_UNPRINTABLE = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co"})


class SourceInvalid(ValueError):
    """A source an administrator tried to save breaks a rule. The message says which."""


class SourceNotFound(LookupError):
    pass


class SourceExists(ValueError):
    pass


class TooManySources(ValueError):
    pass


@dataclass(frozen=True)
class SourceSpec:
    """What the read path needs from a row: never the row itself, so a session is not held."""

    id: str
    label: str
    path: str
    format: str
    keys: Tuple[str, ...]
    enabled: bool


def _printable(value: str) -> bool:
    return not any(unicodedata.category(ch) in _UNPRINTABLE for ch in value)


def validate_id(value: Any) -> str:
    if not isinstance(value, str) or not SOURCE_ID_RE.match(value):
        raise SourceInvalid(
            "id must be 1 to 63 characters: lowercase letters, digits, dot, hyphen or underscore, "
            "starting with a letter or digit."
        )
    return value


def validate_label(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SourceInvalid("label must not be empty.")
    label = value.strip()
    if len(label) > LABEL_MAX:
        raise SourceInvalid(f"label must be at most {LABEL_MAX} characters.")
    if not _printable(label):
        raise SourceInvalid("label must not contain control, format or separator characters.")
    return label


def validate_description(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SourceInvalid("description must be text.")
    text = value.strip()
    if not text:
        return None
    if len(text) > DESCRIPTION_MAX:
        raise SourceInvalid(f"description must be at most {DESCRIPTION_MAX} characters.")
    if not _printable(text):
        raise SourceInvalid("description must not contain control, format or separator characters.")
    return text


def validate_path(value: Any) -> str:
    """An absolute guest path to one file, in its one canonical spelling.

    important: the canonical form is required, not produced. `/srv/app/../../etc/shadow` normalises
    to `/etc/shadow`, and silently storing the normalised form would hide from the reviewer of the
    audit trail what was typed. LXD resolves the path inside the guest, so this is about meaning
    one thing to the operator, the audit and the guest, not about escaping the guest.
    """
    if not isinstance(value, str) or not value:
        raise SourceInvalid("path must not be empty.")
    if not value.startswith("/") or value.startswith("//"):
        raise SourceInvalid("path must be absolute, starting with a single /.")
    if len(value.encode("utf-8")) > MAX_PATH_BYTES:
        raise SourceInvalid(f"path must be at most {MAX_PATH_BYTES} bytes.")
    if not _printable(value) or value != value.strip():
        raise SourceInvalid("path must not contain control characters or leading or trailing spaces.")
    if value.endswith("/") or posixpath.normpath(value) != value:
        raise SourceInvalid(
            "path must name a file in its plain form: no trailing slash, no '.', '..' or doubled slashes."
        )
    for root in _REFUSED_ROOTS:
        if value == root or value.startswith(root + "/"):
            raise SourceInvalid(f"path must not be under {root}, which holds no application files.")
    return value


def validate_format(value: Any) -> str:
    if value not in CREDENTIAL_SOURCE_FORMATS:
        raise SourceInvalid(f"format must be one of {', '.join(CREDENTIAL_SOURCE_FORMATS)}.")
    return value


def _valid_key(fmt: str, key: str) -> bool:
    if fmt == "env":
        return bool(_ENV_KEY_RE.match(key))
    segments = key.split(".")
    if fmt == "json":
        return len(segments) <= _JSON_DEPTH and all(_SEGMENT_RE.match(s) for s in segments)
    # ini: `key` (outside any section) or `section.key`.
    return len(segments) in (1, 2) and all(_SEGMENT_RE.match(s) for s in segments)


_KEY_SHAPE = {
    "env": "a variable name: letters, digits and underscore, not starting with a digit",
    "json": f"a property name, or a dotted path of up to {_JSON_DEPTH} names (letters, digits, hyphen, underscore)",
    "ini": "a key name, or section.key (letters, digits, hyphen, underscore)",
}


def validate_keys(fmt: str, value: Any) -> List[str]:
    if not isinstance(value, list) or not value:
        raise SourceInvalid("keys must name at least one key to return.")
    if len(value) > MAX_KEYS:
        raise SourceInvalid(f"keys may name at most {MAX_KEYS} keys.")
    cleaned: List[str] = []
    for raw in value:
        if not isinstance(raw, str) or not raw.strip():
            raise SourceInvalid("keys must be non-empty names.")
        key = raw.strip()
        if not _valid_key(fmt, key):
            raise SourceInvalid(f"{key[:80]!r} is not a valid {fmt} key. Use {_KEY_SHAPE[fmt]}.")
        if key in cleaned:
            raise SourceInvalid(f"{key!r} is listed twice.")
        cleaned.append(key)
    return cleaned


def validate_source(fields: Dict[str, Any]) -> Dict[str, Any]:
    """The editable fields of a source, cleaned, or SourceInvalid naming the first broken rule."""
    fmt = validate_format(fields.get("format"))
    return {
        "label": validate_label(fields.get("label")),
        "description": validate_description(fields.get("description")),
        "path": validate_path(fields.get("path")),
        "format": fmt,
        "keys": validate_keys(fmt, fields.get("keys")),
        "enabled": bool(fields.get("enabled", True)),
    }


def spec_of(row: CredentialSource) -> SourceSpec:
    """The row as the read path uses it, validated again. SourceInvalid when it no longer passes."""
    validate_id(row.id)
    clean = validate_source({
        "label": row.label, "description": row.description, "path": row.path,
        "format": row.format, "keys": list(row.keys or []), "enabled": row.enabled,
    })
    return SourceSpec(
        id=row.id, label=clean["label"], path=clean["path"], format=clean["format"],
        keys=tuple(clean["keys"]), enabled=bool(row.enabled),
    )


# ── the store ───────────────────────────────────────────────────────────────────────────────────

async def list_sources(db: AsyncSession) -> List[CredentialSource]:
    return list((await db.execute(select(CredentialSource).order_by(CredentialSource.id))).scalars())


async def get_source(db: AsyncSession, source_id: str) -> CredentialSource:
    row = await db.get(CredentialSource, source_id)
    if row is None:
        raise SourceNotFound(source_id)
    return row


async def enabled_spec(db: AsyncSession, source_id: str) -> Optional[SourceSpec]:
    """The source a key asked for, or None when it does not exist or is turned off."""
    if not isinstance(source_id, str) or not SOURCE_ID_RE.match(source_id):
        return None
    row = await db.get(CredentialSource, source_id)
    if row is None or not row.enabled:
        return None
    try:
        return spec_of(row)
    except SourceInvalid as exc:
        # A row that no longer passes is not allow-listed: refused as if absent, never trusted.
        logger.warning("Credential source %s fails validation and is not served: %s", source_id, exc)
        return None


async def enabled_specs(db: AsyncSession) -> List[SourceSpec]:
    specs: List[SourceSpec] = []
    for row in await list_sources(db):
        if not row.enabled:
            continue
        try:
            specs.append(spec_of(row))
        except SourceInvalid as exc:
            logger.warning("Credential source %s fails validation and is not served: %s", row.id, exc)
    return specs


def _audit(action: str, source_id: str, details: Dict[str, Any]) -> None:
    get_activity_logger().log_activity(
        action=action, target_type="credential_source", target_id=source_id, details=details,
    )


def _summary(row: CredentialSource) -> Dict[str, Any]:
    # Paths and key names are configuration, not secrets; values never pass through here.
    return {
        "label": row.label, "path": row.path, "format": row.format,
        "keys": list(row.keys or []), "enabled": bool(row.enabled),
    }


async def create_source(db: AsyncSession, source_id: str, fields: Dict[str, Any], actor: str) -> CredentialSource:
    validate_id(source_id)
    clean = validate_source(fields)
    if await db.get(CredentialSource, source_id) is not None:
        raise SourceExists(source_id)
    count = (await db.execute(select(func.count()).select_from(CredentialSource))).scalar_one()
    if count >= MAX_SOURCES:
        raise TooManySources(str(MAX_SOURCES))
    row = CredentialSource(id=source_id, created_by=actor, updated_by=actor, **clean)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    _audit("deployment.credential_source.create", source_id, {"after": _summary(row)})
    return row


async def update_source(db: AsyncSession, source_id: str, fields: Dict[str, Any], actor: str) -> CredentialSource:
    clean = validate_source(fields)
    row = await get_source(db, source_id)
    before = _summary(row)
    for name, value in clean.items():
        setattr(row, name, value)
    row.updated_by = actor
    await db.commit()
    await db.refresh(row)
    _audit("deployment.credential_source.update", source_id, {"before": before, "after": _summary(row)})
    return row


async def delete_source(db: AsyncSession, source_id: str) -> None:
    row = await get_source(db, source_id)
    before = _summary(row)
    await db.delete(row)
    await db.commit()
    _audit("deployment.credential_source.delete", source_id, {"before": before})


def stamp(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def public_view(specs: Sequence[SourceSpec]) -> List[Dict[str, Any]]:
    """What a key may learn about the sources: enough to configure itself, never a path."""
    return [
        {"id": s.id, "label": s.label, "format": s.format, "keys": list(s.keys)}
        for s in specs if s.enabled
    ]
