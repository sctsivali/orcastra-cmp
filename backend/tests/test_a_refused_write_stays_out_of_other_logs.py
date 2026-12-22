"""A refused request leaves nothing in the log of whoever holds the target it named.

The task journal shows a row to everyone who may see its cluster and project. A caller who names a
cluster of another organization is refused, and the record of that must not carry the caller's
email and text into the other organization's log, claim its running operation, or, with a NUL
byte in a name, take other callers' records down with it.
"""

from types import SimpleNamespace
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException

from app.core import org_scope
from app.routers import integrations
from app.services import write_audit
from app.services.task_journal.repository_types import fit, fit_params
from app.services.task_journal.sink import JournalSink
from app.services.task_journal.sink_mapping import record_to_log_row, record_to_task


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    seen: List[Dict[str, Any]] = []
    monkeypatch.setattr(write_audit.get_activity_logger(), "log_activity", lambda **row: seen.append(row))

    async def owner(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(organization_id=7, organization_slug="other", resolution="exact")

    monkeypatch.setattr(write_audit, "resolve_instance_job_organization", owner)
    return seen


@write_audit.audited_write("network.create", "network", target="name", project="project")
async def _create(name: str, host: str, project: Any = None, db: Any = None) -> None:
    org_scope.verify_project_access(host, project)
    raise HTTPException(status_code=409, detail="exists")


@pytest.mark.parametrize("host,project", [("theirs", "default"), ("shared", "their-project")])
async def test_a_target_out_of_reach_is_a_detail_and_names_no_organization(rows, host, project) -> None:
    scope = org_scope._allowed_clusters_var.set({"mine", "shared"})
    projects = org_scope._visible_projects_var.set({"shared": {"my-project"}})
    try:
        with pytest.raises(HTTPException) as refused:
            await _create("text of mine", host, project)
    finally:
        org_scope._allowed_clusters_var.reset(scope)
        org_scope._visible_projects_var.reset(projects)
    assert refused.value.status_code == 403
    assert len(rows) == 1
    row = rows[0]
    assert row["target_host"] is None and row["target_project"] is None
    assert row.get("target_organization_id") is None
    assert row["target_organization_resolution"] == "ambiguous"
    assert row["details"]["requested_host"] == host


async def test_a_target_in_reach_keeps_its_place(rows) -> None:
    scope = org_scope._allowed_clusters_var.set({"mine"})
    try:
        with pytest.raises(HTTPException):
            await _create("net", "mine", "default")
    finally:
        org_scope._allowed_clusters_var.reset(scope)
    assert (rows[0]["target_host"], rows[0]["target_organization_id"]) == ("mine", 7)


@write_audit.audited_write("lxd.group.create", "group", target="name")
async def _create_group(name: str, host: str, db: Any = None) -> None:
    write_audit.current_write().succeeded()


async def test_a_cluster_wide_write_stays_on_its_cluster_without_default_in_view(rows) -> None:
    scope = org_scope._allowed_clusters_var.set({"shared"})
    projects = org_scope._visible_projects_var.set({"shared": {"my-project"}})
    try:
        await _create_group("operators", "shared")
    finally:
        org_scope._allowed_clusters_var.reset(scope)
        org_scope._visible_projects_var.reset(projects)
    assert rows[0]["target_host"] == "shared"


@pytest.mark.parametrize(
    "cluster,project,named",
    [("granted", "shop", True), ("granted", "other", False), ("elsewhere", "shop", False)],
)
def test_a_raw_proxy_refusal_names_only_a_granted_target(cluster, project, named) -> None:
    key = {"cluster_permissions": [{"cluster_id": "granted", "projects": ["shop"]}]}
    host, owner, asked = integrations._raw_proxy_target(key, SimpleNamespace(cluster_id=cluster), project)
    assert (host, owner) == ((cluster, project) if named else (None, None))
    assert bool(asked) is not named


def _record(**fields: Any) -> Dict[str, Any]:
    return {
        "action": "network.create", "result": "failure",
        "target": {"type": "network", "id": "n", "host": "c", "project": "p"}, **fields,
    }


def test_a_record_without_a_cluster_opens_no_task() -> None:
    record = _record(target={"type": "network", "id": "n", "host": None, "project": None})
    assert record_to_task(record) is None
    assert (record_to_log_row(record) or {}).get("cluster_id") is None


@pytest.mark.parametrize(
    "fields,claims",
    [
        ({"error_code": "FORBIDDEN"}, False),
        ({"error_code": "BUSY"}, False),
        ({"details": {"refused": "forbidden"}}, False),
        ({"error_code": "LXD_TIMEOUT"}, True),
        ({"result": "success"}, True),
    ],
)
async def test_only_a_request_that_was_sent_claims_a_running_operation(monkeypatch, fields, claims) -> None:
    from app.services.task_journal import repository

    claimed: List[Any] = []

    async def claim(_db: Any, **kwargs: Any) -> str:
        claimed.append(kwargs["key"])
        return "task"

    async def insert(_db: Any, **_kwargs: Any) -> str:
        return "own-task"

    monkeypatch.setattr(repository, "claim_operation_for_audit", claim)
    monkeypatch.setattr(repository, "insert_action", insert)
    task = record_to_task(_record(**fields))
    assert await JournalSink()._apply_task(object(), task) == ("task" if claims else "own-task")
    assert bool(claimed) is claims


def test_no_text_reaches_the_database_with_a_nul() -> None:
    assert fit_params({"cluster_id": "a\x00b", "message": "x\x00", "status_code": 3}) == {
        "cluster_id": "ab", "message": "x", "status_code": 3,
    }
    assert fit("resource_name", "\x00") == ""


def test_a_write_that_landed_stays_a_success_when_answering_failed() -> None:
    audit = write_audit.WriteAudit()
    audit.succeeded()
    audit.failed(RuntimeError("the lock could not be released"))
    assert audit.landed and audit.outcome(RuntimeError())["result"] == "success"


@pytest.mark.parametrize(
    "text,kept",
    [
        ("dial tcp 192.0.2.10:8443: connect: connection refused", "connection refused"),
        ("dial tcp [2001:db8::1]:8443: i/o timeout", "i/o timeout"),
    ],
)
def test_a_bare_peer_address_is_taken_out(text, kept) -> None:
    from app.core.error_sanitizer import sanitize_error

    clean = sanitize_error(text)
    assert "192.0.2.10" not in clean and "2001:db8" not in clean and "8443" not in clean
    assert kept in clean


async def test_a_lock_that_cannot_be_released_does_not_undo_the_answer(monkeypatch) -> None:
    from app.services import shared_cluster_audit

    class _Db:
        calls = 0

        async def rollback(self) -> None:
            self.calls += 1
            if self.calls > 1:
                raise ConnectionError("the connection is gone")

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def held(*_args: Any, **_kwargs: Any):
        yield

    monkeypatch.setattr(shared_cluster_audit, "_dialect_name", lambda _db: "postgresql")
    monkeypatch.setattr(shared_cluster_audit, "serialize_cluster_configuration", held)
    async with shared_cluster_audit.serialize_cluster_family(_Db(), "c1", "permissions", wait_seconds=1):
        done = True
    assert done


async def test_the_organization_memo_has_a_ceiling(monkeypatch) -> None:
    from app.services.task_journal import sink as sink_module

    async def nobody(*_args: Any) -> Any:
        return None, None

    monkeypatch.setattr(org_scope, "resolve_cluster_org", nobody)
    monkeypatch.setattr(sink_module, "ORG_MEMO_MAX", 10)
    journal = JournalSink()
    for number in range(50):
        await journal._org_for(object(), f"guess-{number}")
    assert len(journal._org_memo) <= 10
