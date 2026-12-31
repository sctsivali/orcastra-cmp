"""Which address the snap sends browsers to when nobody set one."""

import ipaddress
import pytest

from tests._snap_scripts import load

address = load("address")


def choose(configured="", last="", live4="", live6="", local=(), settled=True) -> str:
    return address.choose(configured, last, live4, live6, lambda a: a in local, settled=settled)


def test_what_the_operator_set_wins() -> None:
    assert choose("dashboard.example.com", "10.0.0.5", "10.0.0.9", local=("10.0.0.5",)) == "dashboard.example.com"


def test_the_default_route_decides_on_a_new_install() -> None:
    assert choose(live4="10.0.0.5", live6="2001:db8::5") == "10.0.0.5"
    assert choose(live6="2001:db8::5") == "2001:db8::5"


def test_before_the_network_is_up_the_last_good_address_stays() -> None:
    assert choose(last="10.0.0.5") == "10.0.0.5"
    assert choose() == "127.0.0.1"


def test_a_changed_address_is_followed() -> None:
    assert choose(last="10.0.0.5", live4="10.0.0.9") == "10.0.0.9"


def test_an_address_this_host_still_has_is_kept() -> None:
    """A VPN or a second card moves the default route; the address people use still answers."""
    assert choose(last="10.0.0.5", live4="10.0.0.77", local=("10.0.0.5", "10.0.0.77")) == "10.0.0.5"


def test_ipv6_that_comes_up_first_does_not_take_over() -> None:
    # Router advertisements arrive before DHCP: a start waits with the known address,
    assert choose(last="10.0.0.5", live6="2001:db8::5", local=("2001:db8::5",), settled=False) == "10.0.0.5"
    # a network that stays IPv6 only is followed,
    assert choose(last="10.0.0.5", live6="2001:db8::5", local=("2001:db8::5",)) == "2001:db8::5"
    # and IPv4 is taken back when it arrives.
    assert choose(last="2001:db8::5", live4="10.0.0.5", live6="2001:db8::5", local=("10.0.0.5", "2001:db8::5")) == "10.0.0.5"


@pytest.mark.parametrize("found, usable", [("10.0.0.5", True), ("2001:db8::5", True), ("127.0.0.1", False), (str(ipaddress.IPv4Address(0xA9FE0304)), False),
                                           ("fe80::1", False), ("0.0.0.0", False), ("::", False), ("", False)])
def test_only_an_address_others_can_reach_counts(found: str, usable: bool) -> None:
    assert address.reachable(found) is usable


@pytest.mark.parametrize("host, port, url", [
    ("10.0.0.5", "6969", "https://10.0.0.5:6969"), ("dashboard.example.com", "443", "https://dashboard.example.com"),
    ("2001:db8::5", "6969", "https://[2001:db8::5]:6969"), ("2001:db8::5", "443", "https://[2001:db8::5]"),
])
def test_the_url_is_written_the_way_a_browser_writes_it(host: str, port: str, url: str) -> None:
    assert address.url_of(host, port) == url


def test_the_last_good_address_is_remembered_and_never_loopback(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(address, "lookup", lambda: ("10.0.0.5", ""))
    monkeypatch.setattr(address, "is_local", lambda a: False)
    assert address.current("", tmp_path, save=True) == "10.0.0.5"
    assert (tmp_path / ".address").read_text() == "10.0.0.5\n"
    monkeypatch.setattr(address, "lookup", lambda: ("", ""))
    assert address.current("", tmp_path, save=True) == "10.0.0.5"
    (tmp_path / ".address").unlink()
    assert address.current("", tmp_path, save=True) == "127.0.0.1"
    assert not (tmp_path / ".address").exists()
    # A name the operator set is not the host's own address.
    assert address.current("dashboard.example.com", tmp_path, save=True) == "dashboard.example.com"
    assert not (tmp_path / ".address").exists()


@pytest.mark.parametrize("kept, used", [("10.0.0.7", "10.0.0.7"), ("127.0.0.1", "127.0.0.1"), ("old.example.com", "127.0.0.1"), ("../x", "127.0.0.1")])
def test_an_install_from_1_0_0_starts_from_the_address_in_its_certificate(tmp_path, monkeypatch, kept: str, used: str) -> None:
    (tmp_path / "certs").mkdir()
    (tmp_path / "certs" / ".host").write_text(kept)
    monkeypatch.setattr(address, "lookup", lambda: ("", ""))
    monkeypatch.setattr(address, "is_local", lambda a: False)
    assert address.current("", tmp_path, save=False) == used
