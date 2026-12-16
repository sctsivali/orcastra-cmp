"""Migration 050 keeps the key's name on a console session it opened, so the session history still
reads "customer via <key name>" after the key is renamed or deleted, like a person's email does.

Nullable, nothing backfilled: a person's row and a key row from 049 read as before (the page falls
back to the key's id).
"""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.models.db_models import SessionAuditLog

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def _migration():
    path = next(VERSIONS.glob("*_050_session_audit_key_name.py"))
    spec = importlib.util.spec_from_file_location("m050", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_revision_follows_049() -> None:
    module = _migration()
    assert module.revision == "050_session_audit_key_name"
    assert module.down_revision == "049_session_audit_key_subject"


def test_upgrade_adds_a_nullable_name_and_downgrade_removes_it(monkeypatch) -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE session_audit_logs (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, "
            "api_key_id TEXT, instance_name TEXT NOT NULL)"
        ))
        conn.execute(text(
            "INSERT INTO session_audit_logs (session_id, api_key_id, instance_name) VALUES ('s-1', 'oak_1', 'web-1')"
        ))
        module = _migration()
        monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(conn)))

        module.upgrade()
        columns = {c["name"]: c for c in inspect(conn).get_columns("session_audit_logs")}
        assert columns["api_key_name"]["nullable"]
        assert tuple(conn.execute(text("SELECT api_key_id, api_key_name FROM session_audit_logs")).one()) == ("oak_1", None)

        module.downgrade()
        assert "api_key_name" not in {c["name"] for c in inspect(conn).get_columns("session_audit_logs")}
        assert conn.execute(text("SELECT count(*) FROM session_audit_logs")).scalar() == 1


def test_the_model_matches_the_migration() -> None:
    column = SessionAuditLog.__table__.c.api_key_name
    # A key's name is at most 100 characters (APIKeyCreateRequest.app_name).
    assert column.type.length == 100 and column.nullable


def test_the_history_names_the_key_by_the_name_it_had(monkeypatch) -> None:
    from tests.test_the_audit_trail_can_be_paged_past_its_first_page import _call, _FakeDB

    db = _FakeDB(total=2)
    key_row, person_row = db.all_rows
    key_row.user_email = None
    key_row.api_key_id, key_row.api_key_name = "oak_1", "WHMCS production"
    key_row.subject_external_id, key_row.subject_email = "client-42", "customer@example.test"

    logs = _call(db, monkeypatch, limit=10, offset=0)["logs"]

    assert logs[0]["integration"] == {
        "api_key_id": "oak_1", "app_name": "WHMCS production",
        "subject_external_id": "client-42", "subject_email": "customer@example.test",
    }
    assert logs[1]["integration"] is None and logs[1]["user_email"] == person_row.user_email
