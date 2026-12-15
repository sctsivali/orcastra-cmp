"""Turning the bytes of a guest's credentials file into the keys an administrator allow-listed.

The guest is untrusted: its owner has root in it and may write anything at the path. So the parsers
never evaluate (no shell expansion, no ini interpolation, no JSON constants such as NaN), return
only the configured keys, and refuse a value that could disguise itself where an integration shows
it (control and bidi characters) or that is larger than a credential.

important: nothing here may put file content into an exception message or a log line. Errors name a
reason and, at most, a configured key name.
"""

from __future__ import annotations

import configparser
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

MAX_VALUE_CHARS = 4096
_BOM = "\ufeff"
_ENV_LINE_RE = re.compile(r"\A(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)\Z")
# A tab is allowed inside a value; every other control, format or separator character is refused.
_REFUSED_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs", "Co"})
_TOP = "\x00top"  # A section name no file can spell (configparser refuses NUL in headers).


class Unreadable(Exception):
    """The file can never yield the keys as it is. `reason` is a fixed code, `key` a configured name."""

    def __init__(self, reason: str, key: Optional[str] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.key = key


class Incomplete(Exception):
    """The file exists but does not parse yet; a guest still writing it looks the same."""


@dataclass
class Parsed:
    fields: Dict[str, str] = field(default_factory=dict)
    missing: List[str] = field(default_factory=list)


def _text(raw: bytes) -> str:
    if b"\x00" in raw:
        raise Unreadable("binary")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Unreadable("not_utf8") from None
    return text[1:] if text.startswith(_BOM) else text


def _checked(key: str, value: str) -> str:
    if len(value) > MAX_VALUE_CHARS:
        raise Unreadable("value_too_long", key)
    if any(ch != "\t" and unicodedata.category(ch) in _REFUSED_CATEGORIES for ch in value):
        raise Unreadable("value_not_printable", key)
    return value


# ── env ─────────────────────────────────────────────────────────────────────────────────────────

_DOUBLE_ESCAPES = {"\\": "\\", '"': '"', "$": "$", "`": "`", "n": "\n", "t": "\t"}


def _unquote_double(body: str) -> str:
    out: List[str] = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body) and body[i + 1] in _DOUBLE_ESCAPES:
            out.append(_DOUBLE_ESCAPES[body[i + 1]])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _env_value(raw: str) -> str:
    """One env value, read like a dotenv file and never like a shell: `$X` stays `$X`."""
    value = raw.strip()
    if value[:1] in ('"', "'"):
        quote = value[0]
        end = value.find(quote, 1)
        # A double quote may be escaped inside; find the first unescaped one.
        if quote == '"':
            end = 1
            while end < len(value):
                if value[end] == "\\":
                    end += 2
                    continue
                if value[end] == '"':
                    break
                end += 1
            else:
                end = -1
        if end == -1:
            # An opening quote with no close: a line cut short by a write still in progress.
            raise Incomplete()
        rest = value[end + 1:].strip()
        if rest and not rest.startswith("#"):
            raise Incomplete()
        body = value[1:end]
        return _unquote_double(body) if quote == '"' else body
    # Unquoted: an inline comment starts at whitespace followed by #.
    comment = re.search(r"\s#", value)
    return value[: comment.start()].rstrip() if comment else value


def _parse_env(text: str) -> Dict[str, str]:
    found: Dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _ENV_LINE_RE.match(stripped)
        if not match:
            continue  # Shell code or noise around the assignments; never evaluated.
        found[match.group(1)] = _env_value(match.group(2))  # The last assignment wins, as in a shell.
    return found


# ── json ────────────────────────────────────────────────────────────────────────────────────────

def _refuse_constant(name: str) -> Any:
    raise Unreadable("not_json_number")


def _json_root(text: str) -> Dict[str, Any]:
    try:
        root = json.loads(text, parse_constant=_refuse_constant)
    except json.JSONDecodeError:
        raise Incomplete() from None
    except ValueError:
        # Python's own limits, such as an integer longer than 4300 digits: no credential is that.
        raise Unreadable("not_json_number") from None
    except RecursionError:
        raise Unreadable("too_deep") from None
    if not isinstance(root, dict):
        raise Unreadable("not_object")
    return root


def _json_lookup(root: Dict[str, Any], key: str) -> Optional[str]:
    node: Any = root
    for segment in key.split("."):
        if not isinstance(node, dict) or segment not in node:
            return None
        node = node[segment]
    if node is None:
        return None
    if isinstance(node, bool):
        return "true" if node else "false"
    if isinstance(node, (int, float)):
        return json.dumps(node)
    if isinstance(node, str):
        return node
    raise Unreadable("value_not_text", key)


# ── ini ─────────────────────────────────────────────────────────────────────────────────────────

def _ini(text: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(
        interpolation=None, strict=False, default_section=_TOP + "default",
        comment_prefixes=("#", ";"), inline_comment_prefixes=None, empty_lines_in_values=False,
    )
    parser.optionxform = str  # type: ignore[assignment,method-assign] - keep the key's own case
    try:
        # Keys before the first section header belong to a section no file can name.
        parser.read_string(f"[{_TOP}]\n{text}")
    except configparser.Error:
        raise Incomplete() from None
    return parser


def _ini_lookup(parser: configparser.ConfigParser, key: str) -> Optional[str]:
    section, _, option = key.rpartition(".")
    section = section or _TOP
    if not parser.has_section(section) or not parser.has_option(section, option):
        return None
    value = parser.get(section, option, raw=True)
    if value is None:
        return None
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    return value


# ── the entry point ─────────────────────────────────────────────────────────────────────────────

def parse(fmt: str, raw: bytes, keys: Sequence[str]) -> Parsed:
    """The configured keys found in the file, and the ones not there yet.

    An empty value counts as missing: an app that writes the file before generating its password
    leaves `ADMIN_PASSWORD=` behind, and the integration should wait rather than show a blank.
    Raises Incomplete when the file does not parse, Unreadable when it never can as written.
    """
    text = _text(raw)
    result = Parsed()
    if fmt == "env":
        env = _parse_env(text)
        values = {key: env.get(key) for key in keys}
    elif fmt == "json":
        root = _json_root(text)
        values = {key: _json_lookup(root, key) for key in keys}
    elif fmt == "ini":
        parser = _ini(text)
        values = {key: _ini_lookup(parser, key) for key in keys}
    else:
        raise Unreadable("unknown_format")
    for key in keys:
        value = values.get(key)
        if value is None or value == "":
            result.missing.append(key)
        else:
            result.fields[key] = _checked(key, value)
    return result
