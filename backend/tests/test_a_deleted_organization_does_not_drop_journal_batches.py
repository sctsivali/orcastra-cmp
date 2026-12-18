"""An event that names a deleted organization is journaled without the id, and so is its batch.

`cluster_log.target_organization_id` and `task_journal.target_organization_id` are foreign keys.
An event raised just before its organization was deleted, or stamped from the 60 s cluster memo
after the delete, named an id that no longer existed: the insert was refused, every retry was
refused the same way, and the whole batch (up to 200 unrelated events) was dropped. Seen on dev on
2026-12-17 when a QA run deleted organizations 580 and 581.
"""

import time

import pytest

from app.services.task_journal.sink import JournalSink
from tests._journal_fakes import FakeResult, FakeSessionMaker, audit_record

LIVE_ORG = 7
GONE_ORG = 581


def _with_org(record, org_id):
    record["target"]["organization_id"] = org_id
    return record


def _respond(existing):
    def respond(sql, params):
        if "FROM organizations WHERE id = ANY" in sql:
            return FakeResult(rows=[(i,) for i in params["ids"] if i in existing])
        return None

    return respond


def _sink(maker):
    sink = JournalSink()
    sink._session_maker = maker
    return sink


def _log_params(maker):
    for db in maker.sessions:
        for sql, params in db.calls:
            if sql.startswith("INSERT INTO cluster_log"):
                return params if isinstance(params, list) else [params]
    return []


def _task_org_ids(maker):
    return [
        params["target_organization_id"]
        for db in maker.sessions
        for sql, params in db.calls
        if isinstance(params, dict) and "target_organization_id" in params and "task_journal" in sql
    ]


@pytest.fixture(autouse=True)
def _no_org(monkeypatch):
    async def none(host, db):
        return (None, None)

    monkeypatch.setattr("app.core.org_scope.resolve_cluster_org", none)


@pytest.mark.asyncio
async def test_a_deleted_id_is_nulled_and_the_rest_of_the_batch_is_written():
    maker = FakeSessionMaker(respond=_respond({LIVE_ORG}))
    stale = _with_org(audit_record("instance.stop", target_id="old"), GONE_ORG)
    stale["event_id"] = "evt-stale"
    good = _with_org(audit_record("instance.start", target_id="new"), LIVE_ORG)
    good["event_id"] = "evt-good"

    await _sink(maker)._write_batch([stale, good])

    rows = {row["event_id"]: row for row in _log_params(maker)}
    assert set(rows) == {"evt-stale", "evt-good"}
    assert rows["evt-stale"]["target_organization_id"] is None
    assert rows["evt-good"]["target_organization_id"] == LIVE_ORG
    assert GONE_ORG not in _task_org_ids(maker)
    assert LIVE_ORG in _task_org_ids(maker)
    checks = [sql for sql in maker.statements if "FROM organizations WHERE id = ANY" in sql]
    assert len(checks) == 1, "one existence check per batch, not per row"
    assert maker.sessions[0].commits == 1


@pytest.mark.asyncio
async def test_a_memoised_cluster_org_that_was_deleted_is_forgotten():
    maker = FakeSessionMaker(respond=_respond(set()))
    sink = _sink(maker)
    sink._org_memo["nuc1"] = (time.monotonic() + 60, (GONE_ORG, "qa-deleted-org"))

    await sink._write_batch([audit_record("instance.start", host="nuc1")])

    assert _log_params(maker)[0]["target_organization_id"] is None
    assert "nuc1" not in sink._org_memo, "the next batch must resolve the cluster again"


@pytest.mark.asyncio
async def test_a_batch_naming_no_organization_costs_no_extra_query():
    maker = FakeSessionMaker(respond=_respond(set()))
    await _sink(maker)._write_batch([audit_record()])
    assert not [sql for sql in maker.statements if "FROM organizations" in sql]
    assert _log_params(maker)
