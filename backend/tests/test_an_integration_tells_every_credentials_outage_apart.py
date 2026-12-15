"""Every 5xx the credentials read answers keeps its code through the server-fault sanitizer.

The sanitizer flattens a 5xx body to its message unless the code is allowlisted. An integration
retries `busy` after 5 seconds, waits out `guest_cooling_down`, and stops on `guest_read_failed`;
flattened, all three read alike and a client polls a resting guest.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.error_sanitizer import public_server_detail

_PACKAGE = Path(__file__).resolve().parents[1] / "app" / "services" / "instance_credentials"
_REFUSAL = re.compile(r'refusal\(\s*"([a-z_]+)",\s*(5\d\d)')
_RAISED = re.compile(r'status_code=(5\d\d),\s*detail=\{"code":\s*"([a-z_]+)"')


def _package_server_codes() -> set[tuple[str, int]]:
    """Each 5xx code the credentials package raises, as refusal("code", 5xx) or a dict detail."""
    found: set[tuple[str, int]] = set()
    for source in _PACKAGE.glob("*.py"):
        text = source.read_text()
        found |= {(code, int(status)) for code, status in _REFUSAL.findall(text)}
        found |= {(code, int(status)) for status, code in _RAISED.findall(text)}
    return found


def test_the_package_still_raises_the_codes_this_test_knows():
    assert {
        ("cluster_unreachable", 503),
        ("cluster_not_pinned", 503),
        ("guest_cooling_down", 503),
        ("busy", 503),
        ("guest_read_failed", 502),
        ("guest_timeout", 504),
        ("budget_unavailable", 503),
    } <= _package_server_codes()


@pytest.mark.parametrize("code,status", sorted(_package_server_codes()))
def test_each_credentials_server_code_reaches_the_client(code: str, status: int):
    shown = public_server_detail(status, {"code": code, "message": "The guest is resting."}, "ref-1")

    assert isinstance(shown, dict), shown
    assert shown["code"] == code
    assert shown["message"] == "The guest is resting."
