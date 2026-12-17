"""Migration 053 adds the sign-in history, empty, and its downgrade drops it.

Empty on purpose: nothing recorded sign-ins before, so every account reads "no earlier sign-in"
until its next one rather than an invented date.
"""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from app.models.account_models import AccountSignIn

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def _migration():
    path = next(VERSIONS.glob("*_053_account_sign_ins.py"))
    spec = importlib.util.spec_from_file_location("m053", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_revision_follows_052() -> None:
    module = _migration()
    assert (module.revision, module.down_revision) == ("053_account_sign_ins", "052_session_audit_end_reason")


def test_upgrade_creates_an_empty_checked_table_and_downgrade_drops_it(monkeypatch) -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    with engine.begin() as conn:
        module = _migration()
        monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(conn)))
        module.upgrade()

        columns = {c["name"] for c in inspect(conn).get_columns("account_sign_ins")}
        assert columns == {c.name for c in AccountSignIn.__table__.columns}
        # The inspector skips expression indexes, so read them off the catalogue.
        indexes = set(conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'account_sign_ins'"
        )).scalars())
        assert {"ix_account_sign_ins_subject_ts", "ix_account_sign_ins_email_ts", "ix_account_sign_ins_ts"} <= indexes
        assert conn.execute(text("SELECT count(*) FROM account_sign_ins")).scalar() == 0
        conn.execute(text(
            "INSERT INTO account_sign_ins (id, issuer, subject, email, signed_in_at) "
            "VALUES ('a', 'iss', 'sub', 'a@example.test', '2026-12-17 00:00:00')"
        ))
        assert conn.execute(text("SELECT method FROM account_sign_ins")).scalar() == "identity_provider"
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(text(
                    "INSERT INTO account_sign_ins (id, issuer, subject, email, signed_in_at, method) "
                    "VALUES ('b', 'iss', 'sub', 'a@example.test', '2026-12-17 00:00:00', 'password')"
                ))

        module.downgrade()
        assert "account_sign_ins" not in inspect(conn).get_table_names()


def test_the_model_matches_the_migration() -> None:
    table = AccountSignIn.__table__
    assert table.c.id.type.length == 36 and table.c.client_ip.type.length == 45
    assert table.c.user_agent.type.length == 256 and table.c.client_ip.nullable
    assert not table.c.signed_in_at.nullable and not table.c.email.nullable
