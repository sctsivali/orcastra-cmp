"""Migration 049 adds the key and customer columns to session_audit_logs, nullable, and keeps rows.

A person's session leaves them empty, so every existing row reads exactly as before. The real
upgrade and downgrade also run on a Postgres copy before a deploy; this pins the revision chain
and both directions' shape on SQLite.
"""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.models.db_models import SessionAuditLog

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
ADDED = {"api_key_id", "subject_external_id", "subject_email"}


def _migration():
    path = next(VERSIONS.glob("*_049_session_audit_key_subject.py"))
    spec = importlib.util.spec_from_file_location("m049", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_revision_follows_048() -> None:
    module = _migration()
    assert module.revision == "049_session_audit_key_subject"
    assert module.down_revision == "048_identity_bindings"


def test_upgrade_adds_nullable_columns_and_downgrade_removes_them(monkeypatch) -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE session_audit_logs (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, "
            "user_id TEXT, user_email TEXT, instance_name TEXT NOT NULL)"
        ))
        conn.execute(text(
            "INSERT INTO session_audit_logs (session_id, user_id, user_email, instance_name) "
            "VALUES ('s-1', 'u-1', 'op@example.test', 'web-1')"
        ))
        module = _migration()
        monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(conn)))

        module.upgrade()
        columns = {c["name"]: c for c in inspect(conn).get_columns("session_audit_logs")}
        indexes = {i["name"] for i in inspect(conn).get_indexes("session_audit_logs")}
        row = conn.execute(text(
            "SELECT user_email, api_key_id, subject_external_id, subject_email FROM session_audit_logs"
        )).one()
        assert all(columns[name]["nullable"] for name in ADDED)
        assert "ix_session_audit_logs_api_key_id" in indexes
        assert tuple(row) == ("op@example.test", None, None, None)

        module.downgrade()
        after = {c["name"] for c in inspect(conn).get_columns("session_audit_logs")}
        assert not (after & ADDED)
        assert conn.execute(text("SELECT count(*) FROM session_audit_logs")).scalar() == 1


def test_the_model_matches_the_migration() -> None:
    table = SessionAuditLog.__table__
    assert {c.name for c in table.columns} >= ADDED
    assert table.c.api_key_id.type.length == 255 and table.c.api_key_id.nullable and table.c.api_key_id.index
    assert table.c.subject_external_id.type.length == 200 and table.c.subject_email.type.length == 320
