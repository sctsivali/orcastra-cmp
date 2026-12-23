"""Mini's nginx sends an image export straight to the backend, unbuffered, for integration keys only.

Every other API call on Mini passes through the frontend's proxy, which drops Content-Length and
relays each byte through Node, while nginx spools up to 1 GB per response to disk. An image export
is a whole disk, so it takes the direct hop an integrator has to CMP's API. The direct hop must
not open any other backend route past the frontend, and a browser's certificate or a forged proxy
header must never ride along.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONF = (ROOT / "mini" / "nginx" / "mini.conf").read_text()
FINGERPRINT = "a" * 64


def _block(opening: str) -> str:
    # Braces inside a quoted string (a regex quantifier such as {64}) do not open a block.
    start = CONF.index(opening)
    depth = 0
    quoted = False
    for index in range(start, len(CONF)):
        char = CONF[index]
        if char == '"':
            quoted = not quoted
        elif quoted:
            continue
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return CONF[start:index + 1]
    raise AssertionError(f"unterminated block {opening!r}")


def _export_block() -> str:
    match = re.search(r'location ~ "\^/api/v1/integrations/image-exports/[^"]+"', CONF)
    assert match, "no image export location in mini/nginx/mini.conf"
    return _block(match.group(0))


def _location_pattern() -> re.Pattern[str]:
    return re.compile(re.search(r'location ~ "([^"]+)"', _export_block()).group(1))


def _raw_line_pattern() -> re.Pattern[str]:
    match = re.search(r'if \(\$request_uri !~ "([^"]+)"\)\s*\{\s*return 404;\s*\}', _export_block())
    assert match, "the raw request line is not re-checked"
    return re.compile(match.group(1))


def _header_values(block: str) -> Dict[str, str]:
    return {name.lower(): value for name, value in re.findall(r"proxy_set_header\s+(\S+)\s+([^;]+);", block)}


def test_the_location_matches_one_export_and_nothing_beside_it() -> None:
    pattern = _location_pattern()
    assert pattern.fullmatch(f"/api/v1/integrations/image-exports/{FINGERPRINT}")
    for path in (
        "/api/v1/integrations/image-exports/",
        f"/api/v1/integrations/image-exports/{FINGERPRINT}/",
        f"/api/v1/integrations/image-exports/{FINGERPRINT.upper()}",
        f"/api/v1/integrations/image-exports/{FINGERPRINT}/../../console-tickets",
        "/api/v1/integrations/console-tickets",
    ):
        assert not pattern.search(path), path


@pytest.mark.parametrize("request_uri", [
    f"/api/v1/integrations/image-exports/{FINGERPRINT}?cluster_id=lab&project=default",
    f"/api/v1/integrations/image-exports/{FINGERPRINT}",
])
def test_the_raw_request_line_of_an_export_passes(request_uri: str) -> None:
    assert _raw_line_pattern().search(request_uri)


@pytest.mark.parametrize("request_uri", [
    # nginx normalises these onto the export path; the backend would read the raw form.
    f"/api/v1/instances/x/../../integrations/image-exports/{FINGERPRINT}",
    f"/api/v1/integrations/./image-exports/{FINGERPRINT}",
    f"/api/v1//integrations/image-exports/{FINGERPRINT}",
    f"/api/v1/integrations/image-exports/%61{FINGERPRINT[1:]}",
    f"/api/v1/integrations%2Fimage-exports/{FINGERPRINT}",
])
def test_a_raw_request_line_that_only_normalises_to_an_export_is_refused(request_uri: str) -> None:
    assert not _raw_line_pattern().search(request_uri)


def test_only_reads_reach_it() -> None:
    assert re.search(r"limit_except GET\s*\{\s*deny all;\s*\}", _export_block())


def test_it_streams_to_the_backend_unbuffered() -> None:
    block = _export_block()
    assert re.search(r"set \$(\w+) http://backend:4050;", block)
    assert re.search(r"proxy_pass \$\w+;", block)
    for directive in ("proxy_buffering off;", "gzip off;", "proxy_http_version 1.1;", "proxy_read_timeout 3600s;"):
        assert directive in block, directive


@pytest.mark.parametrize("header", [
    "X-SSL-Client-Verify", "X-SSL-Client-Cert", "X-SSL-Client-S-DN",
    "X-Auth-Proxy-Secret", "X-Orcastra-Proxy-Auth", "X-Orcastra-Sign-In",
    "CF-Connecting-IP", "True-Client-IP", "Forwarded",
])
def test_no_certificate_secret_or_forged_address_rides_along(header: str) -> None:
    assert _header_values(_export_block()).get(header.lower()) == '""'


def test_the_client_address_is_what_nginx_saw() -> None:
    headers = _header_values(_export_block())
    for header in ("X-Real-IP", "X-Orcastra-Client-IP", "X-Forwarded-For"):
        assert headers.get(header.lower()) == "$orcastra_client_addr", header
    assert headers.get("x-forwarded-proto") == "https"


def test_the_export_hop_sends_what_the_mcp_hop_sends() -> None:
    # Both are integration-key hops straight to the backend: one header set, kept in step.
    mcp: Dict[str, str] = _header_values(_block("location ^~ /api/v1/mcp"))
    export = _header_values(_export_block())
    assert export == mcp


def test_no_other_location_reaches_the_backend_for_an_export() -> None:
    others: List[str] = [m for m in re.findall(r"location [^{]+", CONF) if "image-exports" in m]
    assert len(others) == 1
