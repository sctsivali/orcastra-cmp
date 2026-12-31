"""A My Keys audit row reaches only an Administrator and the person who acted.

The rows carry `cluster_id=<the key's node>` and `resource_name=<key id>`, so cluster and
project scope alone would let every partner on a shared cluster read another partner's key
ids from the Cluster Log. A key id must stay private: it is one half of what another owner's
PFX download needs. The rule exists twice (the SQL and its Python twin), and both are held to
the same answer.

An access request row names who asked for a cluster and who answered. It reaches the people whose own
side holds the whole cluster, not another party on it and not someone who may only look at it.
"""

import contextvars
import os
from typing import Any, Callable, Dict, List, Optional

import pytest
from sqlalchemy import create_engine, literal_column, select, text

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app.core import org_scope  # noqa: E402
from app.core import task_scope  # noqa: E402
from app.models.task_journal_models import ClusterLog  # noqa: E402

ME = "partner-a@example.test"
OTHER = "partner-b@example.test"

ROWS: List[Dict[str, Any]] = [
    {"id": "key-mine", "cluster_id": "nuc1", "project": "default", "resource_type": "ssh_key", "resource_name": "key_a", "actor_email": ME},
    {"id": "key-mine-cased", "cluster_id": "nuc1", "project": "default", "resource_type": "ssh_key", "resource_name": "key_c", "actor_email": ME.upper()},
    {"id": "key-theirs", "cluster_id": "nuc1", "project": "default", "resource_type": "ssh_key", "resource_name": "key_b", "actor_email": OTHER},
    {"id": "cleanup-theirs", "cluster_id": None, "project": None, "resource_type": "ssh_key_cleanup", "resource_name": None, "actor_email": OTHER},
    {"id": "instance-row", "cluster_id": "nuc1", "project": "default", "resource_type": "instance", "resource_name": "web-01", "actor_email": OTHER},
    {"id": "access-theirs", "cluster_id": "nuc1", "project": None, "resource_type": "cluster", "resource_name": "nuc1", "actor_email": OTHER, "action": "cluster.access.approve"},
    {"id": "registered-theirs", "cluster_id": "nuc1", "project": None, "resource_type": "cluster", "resource_name": "nuc1", "actor_email": OTHER, "action": "cluster.register"},
    {"id": "registered-mine", "cluster_id": "nuc1", "project": None, "resource_type": "cluster", "resource_name": "nuc1", "actor_email": ME, "action": "cluster.server_certificate.repin"},
    {"id": "access-mine", "cluster_id": "nuc1", "project": None, "resource_type": "cluster", "resource_name": "nuc1", "actor_email": ME, "action": "cluster.access.request"},
]
COLUMNS = ("id", "cluster_id", "project", "resource_type", "resource_name", "actor_email", "action")


@pytest.fixture(scope="module")
def engine():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(f"CREATE TABLE cluster_log ({', '.join(c + ' TEXT' for c in COLUMNS)})"))
        conn.execute(
            text(f"INSERT INTO cluster_log ({', '.join(COLUMNS)}) VALUES ({', '.join(':' + c for c in COLUMNS)})"),
            [{"action": "ssh_key.create", **row} for row in ROWS],
        )
    return engine


CONTEXTS = {
    "admin": None,
    "partner": {"nuc1"},
    "partner-beside-another-party": {"nuc1"},
    "viewer": {"nuc1"},
}


def _under(name: str, fn: Callable[[], Any]) -> Any:
    def run():
        org_scope._allowed_clusters_var.set(CONTEXTS[name])
        org_scope._tenant_acl_var.set(None)
        org_scope._visible_projects_var.set({"nuc1": {"default"}} if name == "partner-beside-another-party" else None)
        org_scope._view_only_clusters_var.set(frozenset({"nuc1"} if name == "viewer" else ()))
        return fn()

    return contextvars.copy_context().run(run)


def _sql_ids(engine, caller: Optional[str]) -> set:
    conditions = task_scope.log_conditions(ClusterLog, caller_email=caller)
    stmt = select(literal_column("id")).select_from(ClusterLog.__table__).where(*conditions)
    with engine.connect() as conn:
        return {r[0] for r in conn.execute(stmt).all()}


def _row_ids(caller: Optional[str]) -> set:
    return {r["id"] for r in ROWS if task_scope.log_is_visible(r, caller_email=caller)}


def test_an_administrator_reads_every_key_row(engine) -> None:
    assert _under("admin", lambda: _sql_ids(engine, ME)) == {r["id"] for r in ROWS}


def test_a_partner_reads_only_the_key_rows_they_acted_in(engine) -> None:
    by_sql = _under("partner", lambda: _sql_ids(engine, ME))
    assert {"key-mine", "key-mine-cased"} <= by_sql
    assert "key-theirs" not in by_sql
    assert "cleanup-theirs" not in by_sql
    # Ordinary cluster rows keep plain cluster scope.
    assert "instance-row" in by_sql


@pytest.mark.parametrize("name", sorted(CONTEXTS))
@pytest.mark.parametrize("caller", [ME, OTHER, None])
def test_the_sql_and_its_python_twin_agree(engine, name: str, caller: Optional[str]) -> None:
    by_sql = _under(name, lambda: _sql_ids(engine, caller))
    by_row = _under(name, lambda: _row_ids(caller))
    assert by_sql == by_row, f"{name}/{caller}: {by_sql ^ by_row}"


def test_a_caller_without_an_email_sees_no_key_row(engine) -> None:
    assert not {"key-mine", "key-theirs"} & _under("partner", lambda: _sql_ids(engine, None))


@pytest.mark.parametrize("name, seen", [
    ("admin", {"access-mine", "access-theirs"}), ("partner", {"access-mine", "access-theirs"}),
    ("partner-beside-another-party", {"access-mine"}), ("viewer", {"access-mine"}),
])
def test_an_access_request_row_reaches_the_side_that_runs_the_cluster(engine, name: str, seen: set) -> None:
    rows = _under(name, lambda: _sql_ids(engine, ME))
    assert {i for i in rows if i.startswith("access-")} == seen
    assert "instance-row" in rows


@pytest.mark.parametrize("name, seen", [
    ("admin", {"registered-mine", "registered-theirs"}), ("partner", {"registered-mine", "registered-theirs"}),
    ("partner-beside-another-party", {"registered-mine"}), ("viewer", {"registered-mine"}),
])
def test_who_registered_a_cluster_is_told_to_the_side_that_runs_it(engine, name: str, seen: set) -> None:
    """The row carries the registrant's address and the server's, so a buyer on the cluster reads neither."""
    for read in (lambda: _sql_ids(engine, ME), lambda: _row_ids(ME)):
        assert {i for i in _under(name, read) if i.startswith("registered-")} == seen
