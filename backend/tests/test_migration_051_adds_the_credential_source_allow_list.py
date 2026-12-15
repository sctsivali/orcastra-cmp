"""Migration 051 adds the allow-list behind `instance.credentials`, empty, and its downgrade drops it.

Empty on purpose: a fresh upgrade grants no key anything to read until an Administrator lists a file.
"""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from app.models.credential_source_models import CredentialSource

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def _migration():
    path = next(VERSIONS.glob("*_051_credential_sources.py"))
    spec = importlib.util.spec_from_file_location("m051", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_revision_follows_050() -> None:
    module = _migration()
    assert (module.revision, module.down_revision) == ("051_credential_sources", "050_session_audit_key_name")


def test_upgrade_creates_an_empty_checked_table_and_downgrade_drops_it(monkeypatch) -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    with engine.begin() as conn:
        module = _migration()
        monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(conn)))
        module.upgrade()

        columns = {c["name"]: c for c in inspect(conn).get_columns("credential_sources")}
        assert set(columns) == {c.name for c in CredentialSource.__table__.columns}
        assert conn.execute(text("SELECT count(*) FROM credential_sources")).scalar() == 0
        conn.execute(text(
            "INSERT INTO credential_sources (id, label, path, format, keys) "
            "VALUES ('app', 'App', '/root/creds.env', 'env', '[\"A\"]')"
        ))
        row = conn.execute(text("SELECT enabled FROM credential_sources")).one()
        assert bool(row[0]) is True, "a source is on unless an Administrator turns it off"
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(text(
                    "INSERT INTO credential_sources (id, label, path, format, keys) "
                    "VALUES ('bad', 'Bad', '/x', 'yaml', '[\"A\"]')"
                ))

        module.downgrade()
        assert "credential_sources" not in inspect(conn).get_table_names()


def test_the_model_matches_the_migration() -> None:
    table = CredentialSource.__table__
    assert table.c.id.type.length == 63 and table.c.path.type.length == 1024
    assert not table.c["keys"].nullable and not table.c.enabled.nullable
