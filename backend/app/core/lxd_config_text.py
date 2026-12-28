"""Config keys and values that a daemon could read as extra runtime directives.

LXD and Incus write most instance config into the liblxc or QEMU configuration as `key = value`
lines. A line break in a key or a value adds a directive of the caller's choosing, run as root on
the host (LXD GHSA-h48h-p7xx-x84p, Incus GHSA-58vc-fxv9-grp7, fixed in the November 2026 builds).
Every write path refuses one here, so a cluster on an older build is not reachable that way.

Values that are documents by design keep their line breaks: cloud-init and user.* data never reach
the runtime config, image.* is metadata, and raw.* is the owner's own runtime config, which the
shared-cluster policy and the limited-key rule refuse on their own. The syscall lists hold one syscall
per line and go to the seccomp policy file. A tab is ordinary text.
"""

from __future__ import annotations

import re
from typing import Any, Mapping, Optional

_MULTILINE_PREFIXES = ("cloud-init.", "user.", "image.", "raw.")
_MULTILINE_KEYS = frozenset({"security.syscalls.allow", "security.syscalls.deny"})
# Any C0 control, DEL, or whitespace in a key; LXD keys are dotted identifiers.
_BAD_KEY = re.compile(r"[\x00-\x20\x7f]")
# Controls a value may never carry: everything in C0 but tab, line feed and carriage return, and DEL.
_BAD_ANY_VALUE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_LINE_BREAK = re.compile(r"[\r\n]")
# Nested bodies LXD reads config and devices from (a copy's source, a move's target).
_NESTED = ("source", "target")


def _key_problem(where: str, key: Any) -> Optional[str]:
    if not isinstance(key, str) or not key:
        return f"{where} has an empty or non-text key"
    if _BAD_KEY.search(key):
        return f"{where} has a key with a space, line break or control character"
    return None


def _value_problem(where: str, key: str, value: Any, *, multiline: bool) -> Optional[str]:
    if not isinstance(value, str):
        return None
    if _BAD_ANY_VALUE.search(value):
        return f"{where}.{key} carries a control character"
    if not multiline and _LINE_BREAK.search(value):
        return f"{where}.{key} carries a line break"
    return None


def _may_span_lines(key: str) -> bool:
    return key in _MULTILINE_KEYS or key.lower().startswith(_MULTILINE_PREFIXES)


def config_text_problem(config: Any, *, where: str = "config") -> Optional[str]:
    """The first key or value of a config map a daemon could misread, described without its value."""
    if not isinstance(config, Mapping):
        return None
    for key, value in config.items():
        problem = _key_problem(where, key)
        if problem:
            return problem
        problem = _value_problem(where, key, value, multiline=_may_span_lines(key))
        if problem:
            return problem
    return None


def devices_text_problem(devices: Any, *, where: str = "devices") -> Optional[str]:
    """The same for a devices map: names, property keys and every property value are single lines."""
    if not isinstance(devices, Mapping):
        return None
    for name, device in devices.items():
        problem = _key_problem(where, name)
        if problem:
            return problem
        if not isinstance(device, Mapping):
            continue
        for key, value in device.items():
            problem = _key_problem(f"{where}.{name}", key) or _value_problem(
                f"{where}.{name}", key, value, multiline=False
            )
            if problem:
                return problem
    return None


def body_text_problem(body: Any) -> Optional[str]:
    """Config and devices of a request body, including a copy's source or a move's target."""
    if not isinstance(body, Mapping):
        return None
    scopes = [("", body)] + [(f"{name}.", body[name]) for name in _NESTED if isinstance(body.get(name), Mapping)]
    for prefix, scope in scopes:
        problem = config_text_problem(scope.get("config"), where=f"{prefix}config") or devices_text_problem(
            scope.get("devices"), where=f"{prefix}devices"
        )
        if problem:
            return problem
    return None


__all__ = ["body_text_problem", "config_text_problem", "devices_text_problem"]
