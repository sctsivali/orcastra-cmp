"""The credentials parsers read what an app writes and nothing an untrusted guest could smuggle.

The guest's owner has root in it and may write anything at the path, so each format is read
literally (no shell expansion, no ini interpolation, no JSON constants), only the configured keys
come back, and a value that could disguise itself where an integration shows it is refused.
"""

import json

import pytest

from app.services.instance_credentials import parsing
from app.services.instance_credentials.parsing import Incomplete, Unreadable, parse

SECRET = "S3cr3t-Value_42"


# ── env ─────────────────────────────────────────────────────────────────────────────────────────

def test_env_reads_plain_exported_and_quoted_values() -> None:
    raw = (
        "# written by first boot\n"
        "ADMIN_USER=admin\n"
        f"export ADMIN_PASSWORD='{SECRET}'\n"
        'DB_URL="postgres://u:p@db/app" # inline comment after a quote\n'
        "PLAIN=value # a trailing comment\n"
        "  SPACED  =  padded  \n"
    ).encode()
    result = parse("env", raw, ["ADMIN_USER", "ADMIN_PASSWORD", "DB_URL", "PLAIN", "SPACED"])
    assert result.fields == {
        "ADMIN_USER": "admin", "ADMIN_PASSWORD": SECRET, "DB_URL": "postgres://u:p@db/app",
        "PLAIN": "value", "SPACED": "padded",
    }
    assert result.missing == []


def test_env_never_expands_or_runs_anything() -> None:
    raw = b'A=$HOME\nB="$(id)"\nC=`whoami`\nD="a\\"b\\\\c"\n'
    result = parse("env", raw, ["A", "B", "C", "D"])
    assert result.fields == {"A": "$HOME", "B": "$(id)", "C": "`whoami`", "D": 'a"b\\c'}


def test_env_returns_only_the_configured_keys_and_the_last_assignment() -> None:
    raw = b"ADMIN_PASSWORD=old\nROOT_TOKEN=never-returned\nADMIN_PASSWORD=new\n"
    result = parse("env", raw, ["ADMIN_PASSWORD"])
    assert result.fields == {"ADMIN_PASSWORD": "new"}
    assert "never-returned" not in repr(result)


def test_env_an_empty_or_absent_key_is_not_ready_yet() -> None:
    result = parse("env", b"ADMIN_USER=admin\nADMIN_PASSWORD=\n", ["ADMIN_USER", "ADMIN_PASSWORD", "DB_PASSWORD"])
    assert result.fields == {"ADMIN_USER": "admin"}
    assert result.missing == ["ADMIN_PASSWORD", "DB_PASSWORD"]


@pytest.mark.parametrize("raw", [b'A="unterminated\n', b"A='unterminated\n", b'A="x" trailing\n'])
def test_env_a_line_cut_short_is_incomplete(raw: bytes) -> None:
    with pytest.raises(Incomplete):
        parse("env", raw, ["A"])


def test_env_skips_shell_code_around_the_assignments() -> None:
    raw = b"#!/bin/sh\nif [ -f x ]; then\n  echo hi\nfi\nADMIN_PASSWORD=ok\n"
    assert parse("env", raw, ["ADMIN_PASSWORD"]).fields == {"ADMIN_PASSWORD": "ok"}


# ── json ────────────────────────────────────────────────────────────────────────────────────────

def test_json_reads_top_level_and_dotted_keys_as_text() -> None:
    raw = json.dumps({"admin": {"user": "root", "password": SECRET}, "port": 8443, "tls": True, "ratio": 1.5}).encode()
    result = parse("json", raw, ["admin.user", "admin.password", "port", "tls", "ratio"])
    assert result.fields == {"admin.user": "root", "admin.password": SECRET, "port": "8443", "tls": "true", "ratio": "1.5"}


def test_json_null_and_absent_keys_are_not_ready_yet() -> None:
    result = parse("json", b'{"admin": {"user": "root", "password": null}}', ["admin.user", "admin.password", "x.y"])
    assert result.missing == ["admin.password", "x.y"]


@pytest.mark.parametrize("raw", [b'{"admin": {"user": "ro', b"", b"{"])
def test_json_a_file_still_being_written_is_incomplete(raw: bytes) -> None:
    with pytest.raises(Incomplete):
        parse("json", raw, ["admin.user"])


@pytest.mark.parametrize("raw, reason", [
    (b'["a", "b"]', "not_object"),
    (b'{"a": NaN}', "not_json_number"),
    (b'{"a": Infinity}', "not_json_number"),
    (b'{"a": ' + b"9" * 5000 + b"}", "not_json_number"),
    (b"[" * 100_000 + b"]" * 100_000, "too_deep"),
])
def test_json_shapes_no_credentials_file_has_are_refused(raw: bytes, reason: str) -> None:
    with pytest.raises(Unreadable) as refused:
        parse("json", raw, ["a"])
    assert refused.value.reason == reason


def test_json_an_object_where_text_belongs_is_refused_by_key_name() -> None:
    with pytest.raises(Unreadable) as refused:
        parse("json", b'{"admin": {"password": {"nested": 1}}}', ["admin.password"])
    assert (refused.value.reason, refused.value.key) == ("value_not_text", "admin.password")


# ── ini ─────────────────────────────────────────────────────────────────────────────────────────

def test_ini_reads_sectioned_and_top_level_keys_without_interpolation() -> None:
    raw = (
        "TOP_TOKEN = top-level\n"
        "[admin]\n"
        "User = Root\n"
        f"password = \"{SECRET}\"\n"
        "url = %(home)s/x\n"
        "; comment\n"
        "[DEFAULT]\n"
        "shared = d\n"
    ).encode()
    result = parse("ini", raw, ["TOP_TOKEN", "admin.User", "admin.password", "admin.url", "DEFAULT.shared"])
    assert result.fields == {
        "TOP_TOKEN": "top-level", "admin.User": "Root", "admin.password": SECRET,
        "admin.url": "%(home)s/x", "DEFAULT.shared": "d",
    }


def test_ini_keeps_the_keys_own_case() -> None:
    result = parse("ini", b"[a]\nKey=1\n", ["a.key", "a.Key"])
    assert result.fields == {"a.Key": "1"} and result.missing == ["a.key"]


def test_ini_a_broken_file_is_incomplete() -> None:
    with pytest.raises(Incomplete):
        parse("ini", b"[admin\nuser=x\n", ["admin.user"])


# ── every format ────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("fmt, raw", [
    ("env", b"\xef\xbb\xbfA=1\n"),
    ("json", b'\xef\xbb\xbf{"A": "1"}'),
    ("ini", b"\xef\xbb\xbfA=1\n"),
])
def test_a_byte_order_mark_is_ignored(fmt: str, raw: bytes) -> None:
    assert parse(fmt, raw, ["A"]).fields == {"A": "1"}


@pytest.mark.parametrize("raw, reason", [(b"A=1\x00\n", "binary"), (b"A=\xff\xfe\n", "not_utf8")])
def test_a_file_that_is_not_text_is_refused(raw: bytes, reason: str) -> None:
    with pytest.raises(Unreadable) as refused:
        parse("env", raw, ["A"])
    assert refused.value.reason == reason


@pytest.mark.parametrize("value", [
    "a\u202eb",          # right-to-left override: reads as another string where shown
    "a\u200bb",          # zero-width space
    "a\x1b[31mb",        # terminal escape
    "a\x07b",            # bell
])
def test_a_value_that_could_disguise_itself_is_refused(value: str) -> None:
    raw = json.dumps({"password": value}).encode()
    with pytest.raises(Unreadable) as refused:
        parse("json", raw, ["password"])
    assert (refused.value.reason, refused.value.key) == ("value_not_printable", "password")
    assert value not in str(refused.value)


def test_a_tab_and_unicode_letters_are_fine() -> None:
    raw = json.dumps({"password": "pa\tss-ü-密码"}).encode()
    assert parse("json", raw, ["password"]).fields == {"password": "pa\tss-ü-密码"}


def test_a_value_larger_than_any_credential_is_refused() -> None:
    raw = ("A=" + "x" * (parsing.MAX_VALUE_CHARS + 1) + "\n").encode()
    with pytest.raises(Unreadable) as refused:
        parse("env", raw, ["A"])
    assert (refused.value.reason, refused.value.key) == ("value_too_long", "A")
    assert parse("env", ("A=" + "x" * parsing.MAX_VALUE_CHARS).encode(), ["A"]).fields["A"] == "x" * parsing.MAX_VALUE_CHARS


def test_no_error_carries_file_content() -> None:
    for fmt, raw in (("json", b'{"a": "' + SECRET.encode()), ("env", f'A="{SECRET}'.encode()), ("ini", f"[x\n{SECRET}".encode())):
        with pytest.raises((Incomplete, Unreadable)) as refused:
            parse(fmt, raw, ["a", "A", "x.y"])
        assert SECRET not in str(refused.value) and SECRET not in repr(refused.value)
