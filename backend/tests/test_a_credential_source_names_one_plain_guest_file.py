"""A credential source names one guest file in its plain spelling, a format and the keys to return.

The allow-list is the whole security boundary of `instance.credentials`: what is stored here is
what a key may read. So every rule is checked before a row is written, again when a row is read
(a row written before a rule tightened is not trusted), and every change leaves an audit record
naming the path and keys, never a value.
"""

from typing import Any, Dict, List

import pytest

from app.models.credential_source_models import CredentialSource
from app.services.instance_credentials import sources
from app.services.instance_credentials.sources import SourceInvalid, validate_keys, validate_path, validate_source
from tests._sqlite_session import sqlite_session

GOOD: Dict[str, Any] = {
    "label": "WordPress admin", "description": "Written by cloud-init on first boot",
    "path": "/root/.app-credentials.env", "format": "env", "keys": ["ADMIN_USER", "ADMIN_PASSWORD"],
}


@pytest.mark.parametrize("path", ["/root/.app-credentials.env", "/var/lib/app/first login.json", "/opt/app/ä.ini", "/run/secrets/app"])
def test_a_plain_absolute_path_is_accepted(path: str) -> None:
    assert validate_path(path) == path


@pytest.mark.parametrize("path, words", [
    ("", "empty"),
    ("relative/creds.env", "absolute"),
    ("//root/creds.env", "absolute"),
    ("/srv/app/../../etc/shadow", "plain form"),
    ("/srv/./app/creds.env", "plain form"),
    ("/srv//app/creds.env", "plain form"),
    ("/srv/app/", "plain form"),
    ("/", "plain form"),
    ("/proc/self/environ", "/proc"),
    ("/proc", "/proc"),
    ("/sys/kernel/x", "/sys"),
    ("/dev/random", "/dev"),
    ("/root/creds\x00.env", "control"),
    ("/root/creds\n.env", "control"),
    (" /root/creds.env", "absolute"),
    ("/root/creds.env ", "trailing"),
    ("/root/\u202ecreds.env", "control"),
    ("/" + "a" * 1100, "1024"),
])
def test_a_path_that_could_mean_something_else_is_refused(path: str, words: str) -> None:
    with pytest.raises(SourceInvalid) as refused:
        validate_path(path)
    assert words in str(refused.value)


@pytest.mark.parametrize("fmt, keys", [
    ("env", ["ADMIN_PASSWORD", "_x", "a1"]),
    ("json", ["password", "admin.password", "a-b.c_d", "a.b.c.d.e.f"]),
    ("ini", ["token", "admin.password", "DEFAULT.x"]),
])
def test_keys_shaped_for_their_format_are_accepted(fmt: str, keys: List[str]) -> None:
    assert validate_keys(fmt, keys) == keys


@pytest.mark.parametrize("fmt, keys", [
    ("env", []),
    ("env", ["1ABC"]),
    ("env", ["A-B"]),
    ("env", ["A.B"]),
    ("json", ["a..b"]),
    ("json", ["a.b.c.d.e.f.g"]),
    ("json", ["a b"]),
    ("ini", ["a.b.c"]),
    ("env", ["A", "A"]),
    ("env", [f"K{i}" for i in range(21)]),
    ("env", [7]),
])
def test_keys_that_do_not_fit_are_refused(fmt: str, keys: List[Any]) -> None:
    with pytest.raises(SourceInvalid):
        validate_keys(fmt, keys)


@pytest.mark.parametrize("field, value", [
    ("format", "yaml"),
    ("label", ""),
    ("label", "x" * 101),
    ("label", "a\u202eb"),
    ("description", "x" * 501),
])
def test_the_other_fields_are_checked_too(field: str, value: Any) -> None:
    with pytest.raises(SourceInvalid):
        validate_source({**GOOD, field: value})


@pytest.mark.parametrize("source_id", ["", "Upper", "-x", "a" * 64, "a/b", "a b", "x\n"])
def test_an_id_is_a_short_lowercase_slug(source_id: str) -> None:
    with pytest.raises(SourceInvalid):
        sources.validate_id(source_id)


# ── the store ───────────────────────────────────────────────────────────────────────────────────

class _Audit:
    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []

    def log_activity(self, **record: Any) -> str:
        self.records.append(record)
        return "evt"


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> _Audit:
    recorder = _Audit()
    monkeypatch.setattr(sources, "get_activity_logger", lambda: recorder)
    return recorder


@pytest.fixture
def db():
    return sqlite_session(CredentialSource)


async def test_a_source_round_trips_and_every_change_is_audited(db, audit: _Audit) -> None:
    row = await sources.create_source(db, "wordpress", GOOD, "admin@op.test")
    assert (row.id, row.format, row.keys, row.enabled, row.created_by) == (
        "wordpress", "env", ["ADMIN_USER", "ADMIN_PASSWORD"], True, "admin@op.test",
    )
    spec = await sources.enabled_spec(db, "wordpress")
    assert spec is not None and spec.path == "/root/.app-credentials.env" and spec.keys == ("ADMIN_USER", "ADMIN_PASSWORD")

    await sources.update_source(db, "wordpress", {**GOOD, "keys": ["ADMIN_PASSWORD"], "enabled": False}, "other@op.test")
    assert await sources.enabled_spec(db, "wordpress") is None, "a turned-off source is not served"
    assert [s.id for s in await sources.enabled_specs(db)] == []

    await sources.delete_source(db, "wordpress")
    with pytest.raises(sources.SourceNotFound):
        await sources.get_source(db, "wordpress")

    actions = [r["action"] for r in audit.records]
    assert actions == [
        "deployment.credential_source.create", "deployment.credential_source.update", "deployment.credential_source.delete",
    ]
    update = audit.records[1]["details"]
    assert update["before"]["keys"] == ["ADMIN_USER", "ADMIN_PASSWORD"] and update["after"]["enabled"] is False


async def test_an_id_is_taken_once_and_the_list_is_bounded(db, audit: _Audit, monkeypatch: pytest.MonkeyPatch) -> None:
    await sources.create_source(db, "app", GOOD, "a@op.test")
    with pytest.raises(sources.SourceExists):
        await sources.create_source(db, "app", GOOD, "a@op.test")
    monkeypatch.setattr(sources, "MAX_SOURCES", 1)
    with pytest.raises(sources.TooManySources):
        await sources.create_source(db, "app-2", GOOD, "a@op.test")


async def test_an_invalid_write_stores_nothing(db, audit: _Audit) -> None:
    with pytest.raises(SourceInvalid):
        await sources.create_source(db, "app", {**GOOD, "path": "/proc/1/environ"}, "a@op.test")
    assert await sources.list_sources(db) == [] and audit.records == []


async def test_a_stored_row_that_no_longer_passes_is_not_served(db, audit: _Audit) -> None:
    db.add(CredentialSource(id="legacy", label="Old", path="/srv/../etc/shadow", format="env", keys=["X"], enabled=True))
    await db.commit()
    assert await sources.enabled_spec(db, "legacy") is None
    assert await sources.enabled_specs(db) == []


async def test_an_unknown_or_malformed_id_is_not_served(db) -> None:
    assert await sources.enabled_spec(db, "nope") is None
    assert await sources.enabled_spec(db, "../etc") is None


def test_the_key_view_never_names_a_path() -> None:
    spec = sources.SourceSpec(id="a", label="A", path="/secret/where", format="env", keys=("K",), enabled=True)
    off = sources.SourceSpec(id="b", label="B", path="/b", format="env", keys=("K",), enabled=False)
    assert sources.public_view([spec, off]) == [{"id": "a", "label": "A", "format": "env", "keys": ["K"]}]
