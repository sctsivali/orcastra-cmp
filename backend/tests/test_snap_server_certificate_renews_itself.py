"""The certificate the snap makes for its own https port, over the years."""

import datetime as dt
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from tests._snap_scripts import REPO, load

edge = load("edge")
NOW = dt.datetime.now(dt.timezone.utc)
DAY = dt.timedelta(days=1)


def place(certs: Path, start: dt.datetime, end: dt.datetime, names: str = "dashboard.example.com") -> bytes:
    """A certificate as an earlier start of nginx left it."""
    certs.mkdir(exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "dashboard.example.com")])
    made = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(7)
            .not_valid_before(start).not_valid_after(end).sign(key, hashes.SHA256()))
    pem = made.public_bytes(serialization.Encoding.PEM)
    (certs / "server.crt").write_bytes(pem)
    (certs / "server.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (certs / ".host").write_text(names)
    return pem


@pytest.mark.parametrize("start, end, again", [
    (NOW - 400 * DAY, NOW + 425 * DAY, False),
    (NOW - 794 * DAY, NOW + 31 * DAY, False),
    (NOW - 796 * DAY, NOW + 29 * DAY, True),
    (NOW - 830 * DAY, NOW - 5 * DAY, True),
    # Made while the clock of the host was ahead.
    (NOW + 300 * DAY, NOW + 1125 * DAY, True),
])
def test_it_is_made_again_in_its_last_month_and_when_it_does_not_count_yet(tmp_path, start, end, again) -> None:
    old = place(tmp_path / "certs", start, end)
    assert edge.certificate(tmp_path / "certs", "dashboard.example.com", "") is again
    now = (tmp_path / "certs" / "server.crt").read_bytes()
    assert (now != old) is again
    if again:
        fresh = x509.load_pem_x509_certificate(now)
        assert fresh.not_valid_before_utc <= dt.datetime.now(dt.timezone.utc)
        assert fresh.not_valid_after_utc > NOW + 800 * DAY
        assert (tmp_path / "certs" / "server.key").stat().st_mode & 0o077 == 0


def test_one_that_cannot_be_read_is_made_again(tmp_path) -> None:
    place(tmp_path / "certs", NOW - DAY, NOW + 400 * DAY)
    (tmp_path / "certs" / "server.crt").write_text("-----BEGIN CERTIFICATE-----\nhalf")
    assert edge.certificate(tmp_path / "certs", "dashboard.example.com", "") is True


def test_one_of_the_operators_own_is_never_touched(tmp_path) -> None:
    old = place(tmp_path / "certs", NOW - 830 * DAY, NOW - 5 * DAY)
    (tmp_path / "certs" / "custom").touch()
    assert edge.certificate(tmp_path / "certs", "dashboard.example.com", "") is False
    assert edge.renew(tmp_path / "certs") is False
    assert (tmp_path / "certs" / "server.crt").read_bytes() == old


@pytest.mark.parametrize("names", ["dashboard.example.com", "dashboard.example.com console.example.com", "10.0.0.5"])
def test_the_renewed_one_is_for_the_same_names(tmp_path, names: str) -> None:
    place(tmp_path / "certs", NOW - 800 * DAY, NOW + 5 * DAY, names)
    assert edge.renew(tmp_path / "certs") is True
    made = x509.load_pem_x509_certificate((tmp_path / "certs" / "server.crt").read_bytes())
    said = made.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    known = [str(name.value) for name in said]
    assert all(name in known for name in names.split())
    assert (tmp_path / "certs" / ".host").read_text() == names
    assert edge.renew(tmp_path / "certs") is False


def test_before_the_first_start_there_is_nothing_to_renew(tmp_path) -> None:
    assert edge.renew(tmp_path / "certs") is False
    assert not (tmp_path / "certs").exists()


def test_http_on_the_https_port_leads_to_https() -> None:
    for source in ("mini.conf", "zz-console.conf"):
        text = edge.server((REPO / "mini" / "nginx" / source).read_text(), port="6969", data="/data", secret="s", ipv6=False)
        assert "error_page 497 =307 https://$http_host$request_uri;" in text
