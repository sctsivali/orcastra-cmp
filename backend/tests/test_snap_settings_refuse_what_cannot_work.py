"""`snap set orcastra ...` refuses a value that would take the dashboard down, and says why."""

import errno
import ipaddress
import socket

import pytest

from tests._snap_scripts import load

settings = load("snap_settings")

INTERNAL = [54329, 63799, 18200, 18201, 14050, 12025]


@pytest.mark.parametrize("host", [
    "", "dashboard.example.com", "mini", "MINI.Example.com", "localhost", "10.0.0.5", "127.0.0.1", "xn--bcher-kva.example",
    "2001:db8::10", "::1", "fd00::1", "a" * 63 + ".example.com", ".".join(["a" * 61] * 4), "1and1.example", "3com",
])
def test_an_address_a_browser_can_open_is_accepted(host: str) -> None:
    assert settings.host_problem(host) is None


@pytest.mark.parametrize("host, said", [
    ("nama:8443", "https-port"),
    ("dashboard.example.com:443", "https-port"),
    ("10.0.0.5:6969", "https-port"),
    ("[2001:db8::10]:6969", "https-port"),
    ("[2001:db8::10]", "brackets"),
    ("https://dashboard.example.com", "leave out"),
    ("dashboard.example.com/path", "name or address"),
    ("-rf", "name"), ("-rf.example.com", "name"), ("a-.example.com", "name"),
    ("....", "name"), (".example.com", "name"), ("example..com", "name"), ("example.com.", "name"),
    ("999.999.1.1", "IPv4"), ("10.0.0", "IPv4"), ("10.0.0.5.6", "IPv4"), ("1", "IPv4"), ("010.0.0.1", "IPv4"),
    (":::", "IPv6"), ("2001:db8::zz", "IPv6"), ("fe80::1", "link-local"), ("fe80::1%eth0", "IPv6"),
    (str(ipaddress.IPv4Address(0xA9FE0A01)), "link-local"), ("0.0.0.0", "every address"), ("::", "every address"),
    (str(ipaddress.IPv4Address(0xE0000001)), "multicast"), ("ff02::1", "multicast"), ("255.255.255.255", "broadcast"),
    ("under_score.example.com", "name"), ("bücher.example", "xn--"), ("two words", "name"),
    ("name\n", "name"), ("10.0.0.5\n", "name"), (" name", "name"), ("name;reboot", "name"), ("$(id)", "name"), ("name|x", "name"),
    ("a" * 64 + ".example.com", "name"), (".".join(["a" * 63] * 4) + ".com", "name"), ('{"a":1}', "name"),
])
def test_anything_else_is_refused_with_a_reason(host: str, said: str) -> None:
    problem = settings.host_problem(host)
    assert problem is not None and said in problem, problem
    assert "\n" not in problem


@pytest.mark.parametrize("port", ["1", "443", "6969", "8443", "65535"])
def test_a_port_number_is_accepted(port: str) -> None:
    assert settings.port_problem(port, current=int(port)) is None


@pytest.mark.parametrize("port", ["0", "65536", "-1", "0443", "+443", "4 43", "443\n", "abc", "6969.0", "1e3", "٤٤٣", "99999999999", "[1]"])
def test_a_port_that_is_no_port_is_refused(port: str) -> None:
    assert "between 1 and 65535" in settings.port_problem(port, current=6969)


@pytest.mark.parametrize("port", INTERNAL)
def test_a_port_of_the_snap_itself_is_refused(port: int) -> None:
    # Also when a 1.0.0 install already runs with it.
    assert "Orcastra itself" in settings.port_problem(str(port), current=port)


def test_the_internal_ports_are_the_ones_the_launchers_use() -> None:
    from tests._snap_scripts import BIN

    text = (BIN / "common.sh").read_text()
    in_shell = {int(line.split("=")[1]) for line in text.splitlines() if line.split("=")[0].endswith("_PORT") and line.split("=")[1].isdigit()}
    assert in_shell == set(settings.INTERNAL_PORTS) == set(INTERNAL)


@pytest.mark.parametrize("family, address", [(socket.AF_INET, "127.0.0.1"), (socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")])
def test_a_port_another_program_listens_on_is_refused(family: int, address: str) -> None:
    with socket.socket(family) as other:
        if family == socket.AF_INET6:
            other.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        other.bind((address, 0))
        other.listen()
        port = other.getsockname()[1]
        assert "another program" in settings.port_problem(str(port), current=6969)
        # The port nginx itself holds is not somebody else's.
        assert settings.port_problem(str(port), current=port) is None
    assert settings.port_problem(str(port), current=6969) is None


def test_a_host_without_ipv6_has_no_port_taken_for_that_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    real = socket.socket

    def ipv4_only(family=socket.AF_INET, *rest, **named):
        if family == socket.AF_INET6:
            raise OSError(errno.EAFNOSUPPORT, "Address family not supported by protocol")
        return real(family, *rest, **named)

    with real(socket.AF_INET) as free:
        free.bind(("127.0.0.1", 0))
        port = str(free.getsockname()[1])
    monkeypatch.setattr(settings.socket, "socket", ipv4_only)
    assert settings.port_problem(port, current=6969) is None


@pytest.mark.parametrize("length, fits", [(253, True), (254, False)])
def test_a_name_is_as_long_as_dns_allows(length: int, fits: bool) -> None:
    name = ".".join(["a" * 62] * 4)
    name = "b" * (length - len(name) - 1) + "." + name
    assert len(name) == length
    assert (settings.host_problem(name) is None) is fits


@pytest.mark.parametrize("console, host, said", [
    ("10.0.0.5", "", "name"), ("2001:db8::1", "", "name"), ("console.example.com:443", "", "https-port"),
    ("dashboard.example.com", "dashboard.example.com", "differ"), ("Dashboard.example.com", "dashboard.example.com", "differ"),
    ("-x", "", "name"),
])
def test_a_console_name_that_cannot_work_is_refused(console: str, host: str, said: str) -> None:
    assert said in settings.console_problem(console, host)


@pytest.mark.parametrize("console", ["", "console.example.com"])
def test_a_console_name_of_its_own_is_accepted(console: str) -> None:
    assert settings.console_problem(console, "dashboard.example.com") is None


def test_the_command_names_the_setting_and_fails(capsys: pytest.CaptureFixture[str]) -> None:
    assert settings.main(["check", "nama:8443", "6969", "", "6969"]) == 1
    assert capsys.readouterr().err.startswith("host: ")
    assert settings.main(["check", "", "14050", "", "6969"]) == 1
    assert capsys.readouterr().err.startswith("https-port: ")
    assert settings.main(["check", "dashboard.example.com", "6969", "console.example.com", "6969"]) == 0
    # The first install has no port of nginx to compare with yet.
    assert settings.main(["check", "dashboard.example.com", "", "", ""]) == 0


@pytest.mark.parametrize("stored, kept", [
    (("nama:8443", "14050", ""), ("", "6969", "")),
    (("dashboard.example.com", "443", "console.example.com"), ("dashboard.example.com", "443", "console.example.com")),
    (("....", "", "10.0.0.5"), ("", "6969", "")),
    (("....", "abc", ""), ("", "6969", "")),
])
def test_a_bad_value_1_0_0_accepted_is_dropped_on_update(stored, kept, capsys: pytest.CaptureFixture[str]) -> None:
    """Refusing it there would undo the update; the dashboard was down with it anyway."""
    assert settings.main(["clean", *stored]) == 0
    out = capsys.readouterr()
    assert tuple(out.out.rstrip("\n").split("|")) == kept
    assert bool(out.err) == (stored[0] != kept[0] or stored[2] != kept[2])


def test_a_port_in_use_does_not_stop_an_update(capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = str(other.getsockname()[1])
        assert settings.main(["clean", "", port, ""]) == 0
    assert capsys.readouterr().out == f"|{port}|\n"
