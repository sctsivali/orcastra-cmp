"""Migration 055 adds one nullable column. Going back drops it, with the requests that hid a name."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.models.cluster_access_models import ClusterAccessRequest

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def _migration(name: str):
    path = next(VERSIONS.glob(f"*_{name}.py"))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_it_adds_the_column_and_going_back_reveals_no_name(monkeypatch) -> None:
    before, module = _migration("054_cluster_access_requests"), _migration("055_access_request_asked_as")
    assert (module.revision, module.down_revision) == ("055_access_request_asked_as", before.revision)
    engine = create_engine("sqlite://", poolclass=StaticPool)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE organizations (id INTEGER PRIMARY KEY)"))
        operations = Operations(MigrationContext.configure(conn))
        monkeypatch.setattr(before, "op", operations)
        monkeypatch.setattr(module, "op", operations)
        before.upgrade()
        conn.execute(text(
            "INSERT INTO cluster_access_requests (id, cluster_id, registration_id, requester_email, match_code, "
            "state, round, attempts, expires_at, created_at, updated_at) VALUES "
            "('r1', 'lab', 'reg', 'a@example.test', 'K7 42', 'pending', 1, 0, '2027-01-01', '2026-12-25', '2026-12-25')"
        ))
        module.upgrade()
        found = {c["name"]: c["nullable"] for c in inspect(conn).get_columns("cluster_access_requests")}
        assert found == {c.name: c.nullable for c in ClusterAccessRequest.__table__.columns}
        assert conn.execute(text("SELECT asked_as FROM cluster_access_requests")).all() == [(None,)]
        conn.execute(text(
            "INSERT INTO cluster_access_requests (id, cluster_id, registration_id, requester_email, match_code, "
            "state, round, attempts, expires_at, created_at, updated_at, asked_as) VALUES "
            "('r2', 'lab', 'reg', 'b@example.test', 'K7 42', 'pending', 1, 0, '2027-01-01', '2026-12-25', '2026-12-25', 'new'), "
            "('r3', 'lab', 'reg', 'c@example.test', 'K7 42', 'approved', 1, 0, '2027-01-01', '2026-12-25', '2026-12-25', 'new')"
        ))
        module.downgrade()
        assert "asked_as" not in {c["name"] for c in inspect(conn).get_columns("cluster_access_requests")}
        assert conn.execute(text("SELECT id FROM cluster_access_requests ORDER BY id")).all() == [("r1",), ("r3",)]
