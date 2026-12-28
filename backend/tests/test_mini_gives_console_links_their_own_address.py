"""Mini's console-only address: a customer's console link asks for no certificate and opens nothing else.

The dashboard's nginx server asks every browser for a certificate, so a customer who holds any gets
a picker before the console. PUBLIC_CONSOLE_URL names a second server that serves the console page,
its files, its two calls and its sockets, and answers 404 to the rest of the dashboard.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Dict, List

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CONF = (ROOT / "mini" / "nginx" / "zz-console.conf").read_text()
SCRIPT = ROOT / "mini" / "nginx" / "console-host.envsh"
CODE = re.sub(r"(?m)^\s*#.*$", "", CONF)
LOCATIONS: List[tuple[str, str]] = re.findall(
    r'location\s+((?:=|\^~|~)\s+(?:"[^"]+"|\S+)|/)\s*\{((?:[^{}]|\{[^{}]*\})*)\}', CODE)


def _location(path: str) -> str:
    """The body nginx picks for a normalised path: exact, then ^~ prefix, then the first regex."""
    for opening, body in LOCATIONS:
        if opening == f"= {path}":
            return body
    prefixes = [(o[3:], b) for o, b in LOCATIONS if o.startswith("^~ ") and path.startswith(o[3:])]
    if prefixes:
        return max(prefixes)[1]
    for opening, body in LOCATIONS:
        if opening.startswith("~ ") and re.search(opening[2:].strip('"'), path):
            return body
    return next(body for opening, body in LOCATIONS if opening == "/")


def _console_name(console: str, dashboard: str = "https://dashboard.example.com:6969") -> str:
    env = {"PATH": os.environ["PATH"], "PUBLIC_CONSOLE_URL": console, "DASHBOARD_URL": dashboard,
           "CONSOLE_SERVER_NAME": "console.invalid"}
    out = subprocess.run(["sh", "-ec", f". {SCRIPT}; printf %s \"$CONSOLE_SERVER_NAME\""],
                         env=env, capture_output=True, text=True, check=True)
    return out.stdout


def test_it_never_asks_for_a_certificate_and_never_forwards_one() -> None:
    assert re.search(r"ssl_verify_client\s+off;", CODE)
    headers: Dict[str, str] = {n.lower(): v for n, v in re.findall(r"proxy_set_header\s+(\S+)\s+([^;]+);", CODE)}
    for name in ("x-ssl-client-verify", "x-ssl-client-cert", "x-ssl-client-s-dn", "x-orcastra-proxy-auth",
                 "x-orcastra-sign-in", "cf-connecting-ip", "true-client-ip", "forwarded"):
        assert headers[name] == '""', name
    for name in ("x-real-ip", "x-orcastra-client-ip", "x-forwarded-for"):
        assert headers[name] == "$remote_addr", name
    # Every hop shares the server's headers: one proxy_set_header in a location would drop them all.
    assert all("proxy_set_header" not in body for _, body in LOCATIONS)


@pytest.mark.parametrize("path,upstream,methods", [
    ("/console-launch", "frontend", "GET"),
    ("/_next/static/chunks/main.js", "frontend", "GET"),
    ("/spice-html5/main.js", "frontend", "GET"),
    ("/favicon.ico", "frontend", "GET"),
    ("/api/auth/session", "frontend", "GET"),
    ("/api/csp-report", "frontend", "POST"),
    ("/api/v1/public/branding/assets/logo_light", "frontend", "GET"),
    ("/api/v1/console-launch/redeem", "frontend", "POST"),
    ("/api/v1/console-launch/tickets", "frontend", "POST"),
    ("/api/v1/console-launch/ws/terminal", "backend", None),
    ("/api/v1/console-launch/ws/console", "backend", None),
])
def test_what_the_console_page_needs_is_open(path: str, upstream: str, methods: str | None) -> None:
    body = _location(path)
    assert f"proxy_pass $console_{upstream};" in body
    assert (f"limit_except {methods} {{ deny all; }}" in body) if methods else ("limit_except" not in body)


@pytest.mark.parametrize("path", [
    "/", "/operators", "/login", "/console-launch/x", "/api/v1/vms", "/api/v1/auth/cert", "/api/v1/mcp",
    "/api/v1/ws-tickets", "/api/v1/integrations/console-tickets", "/api/v1/terminal/ws/web-1",
    "/api/v1/console-launch/ws/other", "/api/auth/signin", "/_next/image", "/geo/world.json", "/healthz",
])
def test_the_rest_of_the_dashboard_is_not_there(path: str) -> None:
    assert _location(path).strip() == "return 404;"


@pytest.mark.parametrize("raw,odd", [
    ("/console-launch?_rsc=1", False), ("/api/v1/console-launch/ws/console?ticket=a%2Fb//..", False),
    ("/_next/static/chunks/app/%5B...slug%5D/page.js", False),
    ("/_next/static/../../operators", True), ("/x/..", True), ("/operators\\..\\console-launch", True),
    ("/operators/..%2fconsole-launch", True), ("/x/%2E%2E/console-launch", True), ("//console-launch", True),
    ("/operators;/console-launch", True), ("/_next/static/%252e/x", True),
])
def test_a_path_that_reads_two_ways_is_recognised(raw: str, odd: bool) -> None:
    pattern = re.search(r'map \$request_uri \$console_odd_path \{[^}]*"~\*([^"]+)"\s+1;', CODE)
    assert pattern
    # nginx reads a doubled backslash inside quotes as one before it compiles the pattern.
    assert bool(re.search(pattern.group(1).replace("\\\\", "\\"), raw, re.IGNORECASE)) is odd


@pytest.mark.parametrize("url,name", [
    ("https://console.example.com:6969", "console.example.com"),
    ("https://Console.Example.com/", "console.example.com"),
    ("", "console.invalid"),
    ("http://console.example.com", "console.invalid"),
    ("https://203.0.113.7:6969", "console.invalid"),
    ("https://[2001:db8::7]:6969", "console.invalid"),
    ("https://dashboard.example.com", "console.invalid"),
    ("https://DASHBOARD.example.com:443", "console.invalid"),
    ("https://console.example.com/path", "console.invalid"),
    ("https://a.example.com b.example.com", "console.invalid"),
    ("https://x;return 200;", "console.invalid"),
    ("https://..", "console.invalid"),
])
def test_only_a_name_of_its_own_is_used(url: str, name: str) -> None:
    """Any other value would take the dashboard's own requests, or still ask for a certificate."""
    assert _console_name(url) == name


def test_the_compose_wires_the_address_to_the_links_and_to_nginx() -> None:
    services = yaml.safe_load((ROOT / "docker-compose.mini.yml").read_text())["services"]
    assert ("PUBLIC_DASHBOARD_URL=${PUBLIC_CONSOLE_URL:-${PUBLIC_DASHBOARD_URL:-${NEXTAUTH_URL}}}"
            in services["backend"]["environment"])
    nginx = services["nginx"]
    environment = dict(entry.split("=", 1) for entry in nginx["environment"])
    # A script that did not run leaves the server unused instead of nginx refusing to start.
    assert environment["CONSOLE_SERVER_NAME"] == "console.invalid"
    assert environment["DASHBOARD_URL"] == "${NEXTAUTH_URL}"
    substituted = re.compile(environment["NGINX_ENVSUBST_FILTER"].replace("$$", "$"))
    names = set(re.findall(r"\$\{([A-Z_]+)\}", CONF + (ROOT / "mini" / "nginx" / "mini.conf").read_text()))
    assert names == {"AUTH_PROXY_SECRET", "CONSOLE_SERVER_NAME"} and all(substituted.search(name) for name in names)
    mounts = [volume.split(":")[1] for volume in nginx["volumes"]]
    templates = sorted(Path(m).name for m in mounts if m.startswith("/etc/nginx/templates/"))
    # nginx answers an unknown name with the first server it reads: the dashboard's.
    assert templates[0] == "default.conf.template" and "zz-console.conf.template" in templates
    # The host name has to be known before the image renders the templates (its script 20).
    assert "/docker-entrypoint.d/19-console-host.envsh" in mounts
    assert os.access(SCRIPT, os.X_OK), "nginx's entrypoint skips a script that is not executable"


def test_the_edge_never_compresses_json_the_application_left_alone() -> None:
    """Its length would give away the secret the application kept out of its own compression."""
    main = (ROOT / "mini" / "nginx" / "mini.conf").read_text()
    types = re.search(r"gzip_types\s+([^;]+);", main)
    assert types and not any("json" in kind for kind in types.group(1).split())
    assert "gzip on" not in CODE
