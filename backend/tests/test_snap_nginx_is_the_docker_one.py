"""The snap's nginx configuration is made from the files Docker Mini mounts, so a security fix in
mini/nginx reaches both."""

import re

import pytest

from tests._snap_scripts import BIN, REPO, load

edge = load("edge")
MINI = (REPO / "mini" / "nginx" / "mini.conf").read_text()
CONSOLE = (REPO / "mini" / "nginx" / "zz-console.conf").read_text()


def rendered(ipv6: bool = False, port: str = "6969"):
    return (edge.server(MINI, port=port, data="/data", secret="s3cret", ipv6=ipv6),
            edge.server(CONSOLE, port=port, data="/data", secret="s3cret", ipv6=ipv6, console="console.example.com"))


@pytest.mark.parametrize("text", rendered())
def test_nothing_of_docker_is_left(text: str) -> None:
    code = "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))
    assert not re.search(r"\$\{|frontend:2025|backend:4050|127\.0\.0\.11|/etc/nginx/certs|/var/log/nginx|http2 on|listen 443", code)
    assert "listen 6969 ssl http2;" in code and "/data/certs/server.crt" in code and "/data/nginx/logs/access.log" in code


def test_every_other_line_is_the_docker_one() -> None:
    dashboard, console = rendered()
    for source, text in ((MINI, dashboard), (CONSOLE, console)):
        theirs = [line for line in source.splitlines() if not re.search(
            r"listen |http2 on|resolver |/etc/nginx/|/var/log/|frontend:2025|backend:4050|\$\{", line)]
        ours = text.splitlines()
        missing = [line for line in theirs if line not in ours]
        assert not missing


def test_answers_that_can_hold_a_secret_are_not_compressed() -> None:
    dashboard, _ = rendered()
    types = re.search(r"gzip_types ([^;]*);", dashboard).group(1)
    assert "application/json" not in types


def test_the_port_docker_uses_is_a_port_like_any_other() -> None:
    for text in rendered(port="443", ipv6=True):
        assert "listen 443 ssl http2;" in text and "listen [::]:443 ssl http2;" in text


def test_an_ipv6_host_is_listened_on() -> None:
    for text in rendered(ipv6=True):
        assert "listen 6969 ssl http2;" in text and "listen [::]:6969 ssl http2;" in text
    for text in rendered():
        assert "[::]" not in text


def test_both_sides_of_the_port_are_taken_wherever_the_host_has_them(monkeypatch) -> None:
    """The side nginx leaves free is one another user of the host can listen on."""
    address = load("address")
    assert address.has_ipv6() is True

    def without(*_args):
        raise OSError(97, "Address family not supported by protocol")

    monkeypatch.setattr(address.socket, "socket", without)
    assert address.has_ipv6() is False
    assert "ipv6=address.listens_on_ipv6(port)" in (BIN / "edge.py").read_text()


def test_a_change_in_the_docker_file_that_this_cannot_follow_is_loud() -> None:
    with pytest.raises(ValueError, match="listen"):
        edge.server(MINI.replace("listen 443 ssl;", "listen 8443 ssl;"), port="6969", data="/d", secret="s", ipv6=False)
    with pytest.raises(ValueError, match="left"):
        edge.server(MINI + "\n# ok\nserver { set $x http://vault:8200; proxy_pass ${OTHER}; }\n", port="6969", data="/d", secret="s", ipv6=False)


@pytest.mark.parametrize("console, dashboard, name", [
    ("", "dashboard.example.com", "console.invalid"), ("console.example.com", "dashboard.example.com", "console.example.com"),
])
def test_the_console_server_answers_only_to_its_own_name(tmp_path, console: str, dashboard: str, name: str) -> None:
    edge.write(tmp_path, source=REPO / "mini" / "nginx", template=REPO / "snap/local/conf/nginx.conf.in", snap="/snap", data="/data",
               port="6969", secret="s3cret", ipv6=False, console=console)
    assert f"server_name {name};" in (tmp_path / "console.conf").read_text()
    main = (tmp_path / "nginx.conf").read_text()
    assert main.index("dashboard.conf") < main.index("console.conf"), "the first server answers every other name"
    assert "@" not in main
    assert all((tmp_path / f).stat().st_mode & 0o077 == 0 for f in ("nginx.conf", "dashboard.conf", "console.conf"))


def test_the_backend_can_tell_nginx_from_the_frontend() -> None:
    """Docker gives each a network address. A sign-in is recorded only when the frontend asks for it."""
    frame = (REPO / "snap" / "local" / "conf" / "nginx.conf.in").read_text()
    common, backend = (BIN / "common.sh").read_text(), (BIN / "run-backend").read_text()
    nginx = re.search(r"^ *proxy_bind (127\.0\.0\.\d+);$", frame, re.M)
    frontend = re.search(r"FRONTEND_PROXY_HOSTS=(127\.0\.0\.\d+)\b", common)
    assert nginx and frontend and nginx[1] != frontend[1]
    assert "proxy_bind" not in MINI + CONSOLE, "a server of its own would leave the frame's address"
    # The backend then sees http on every call, and a redirect it makes has to stay on https.
    assert "proxy_redirect http://$http_host/ https://$http_host/;" in frame and "proxy_redirect" not in MINI + CONSOLE
    # Uvicorn takes a client's address from X-Forwarded-For when the caller is 127.0.0.1.
    assert "--no-proxy-headers" in backend
