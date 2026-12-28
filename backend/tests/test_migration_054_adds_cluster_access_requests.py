"""Migration 054 adds the access requests and the view-only grants, both empty, and drops them again."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import StaticPool

from app.models.cluster_access_models import ClusterAccessRequest, ClusterViewer

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
MODELS = (ClusterAccessRequest, ClusterViewer)
# Added by 055.
LATER = {"asked_as"}


def _migration():
    path = next(VERSIONS.glob("*_054_cluster_access_requests.py"))
    spec = importlib.util.spec_from_file_location("m054", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_revision_follows_053() -> None:
    module = _migration()
    assert (module.revision, module.down_revision) == ("054_cluster_access_requests", "053_account_sign_ins")


def test_upgrade_creates_what_the_models_name_and_downgrade_drops_it(monkeypatch) -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE organizations (id INTEGER PRIMARY KEY)"))
        module = _migration()
        monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(conn)))
        module.upgrade()
        for model in MODELS:
            table = model.__table__
            found = {c["name"]: c["nullable"] for c in inspect(conn).get_columns(table.name)}
            assert found == {c.name: c.nullable for c in table.columns if c.name not in LATER}
            indexes = set(conn.execute(text(
                f"SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = '{table.name}'"
            )).scalars())
            assert {index.name for index in table.indexes} <= indexes
            assert conn.execute(text(f"SELECT count(*) FROM {table.name}")).scalar() == 0
        module.downgrade()
        assert not {m.__tablename__ for m in MODELS} & set(inspect(conn).get_table_names())
