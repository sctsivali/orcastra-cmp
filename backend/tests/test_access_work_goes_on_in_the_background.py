"""Nobody watches an approval or a removal after the click: the background loop finishes them.

The other access tests call each step themselves. These run the loop, the signed post and the
housekeeping the way a worker does.
"""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models.cluster_access_models import ClusterAccessRequest, ClusterViewer
from app.models.cluster_registration_models import ClusterRegistration
from app.models.db_models import Organization
from app.services import cluster_generations, orcahub_webhook
from app.services.cluster_access import delivery, requests, sweeper
from tests._cluster_access_world import (
    ASKER, LOCAL, LONER, RUNNER, STRANGER, SYNCED, SYNCED_RUNNER, admin, maker, user, world,
)
from tests.test_an_approval_reaches_orcahub_or_says_it_did_not import _approved, _tick, hub  # noqa: F401

DAY = timedelta(days=1)


def _ago(**span):
    return datetime.now(timezone.utc) - timedelta(**span)


# ── the loop ───────────────────────────────────────────────────────────────────────────────────


async def test_the_loop_runs_every_step_and_outlives_one_that_fails(monkeypatch) -> None:
    ran = {name: 0 for name in ("approvals", "removals", "expire", "prune")}

    def _step(name, *, fails=False):
        async def step(_maker):
            ran[name] += 1
            if fails:
                raise RuntimeError("the database went away")
        return step

    monkeypatch.setattr(sweeper, "_STEPS", (_step("approvals", fails=True), _step("removals")))
    monkeypatch.setattr(sweeper, "_HOUSEKEEPING", (_step("expire", fails=True), _step("prune")))
    sweeper.start_cluster_access_sweeper(maker(None), interval=0.01)
    try:
        for _ in range(200):
            if min(ran.values()) and ran["removals"] > 2:
                break
            await asyncio.sleep(0.01)
    finally:
        await sweeper.stop_cluster_access_sweeper()
    assert ran["approvals"] > 2 and ran["removals"] > 2, ran
    assert ran["expire"] and ran["prune"], ran


def test_approvals_and_removals_are_both_on_the_loop() -> None:
    from app.services import member_removals

    assert sweeper._STEPS == (sweeper.sweep_once, sweeper.settle_arrivals, member_removals.sweep)
    assert sweeper._HOUSEKEEPING == (sweeper.expire_and_prune, member_removals.prune)


async def test_an_approval_wakes_the_loop_instead_of_waiting_for_its_tick(monkeypatch) -> None:
    passes = []

    async def step(_maker):
        passes.append(1)

    monkeypatch.setattr(sweeper, "_STEPS", (step,))
    monkeypatch.setattr(sweeper, "_HOUSEKEEPING", ())
    monkeypatch.setattr(sweeper.random, "uniform", lambda *_: 0)
    sweeper.start_cluster_access_sweeper(maker(None), interval=60)
    try:
        await asyncio.sleep(0.02)
        assert len(passes) == 1
        sweeper.kick()
        await asyncio.sleep(0.02)
        assert len(passes) == 2
    finally:
        await sweeper.stop_cluster_access_sweeper()


# ── the signed post ────────────────────────────────────────────────────────────────────────────


async def test_what_orcahub_answers_comes_back_through_the_signed_post(hub, monkeypatch) -> None:  # noqa: F811
    posted = []

    async def _post(url, *, content, headers):
        posted.append((url, json.loads(content), headers))
        return 200, json.dumps({"status": "processed", "outcome": "added", "memberEmail": ASKER,
                                "role": "PARTNER", "rosterPush": "scheduled"}).encode()

    monkeypatch.setattr(orcahub_webhook, "post_to_app", _post)
    monkeypatch.setattr(delivery, "_post_signed", orcahub_webhook._post_signed)
    db, row = await _approved()
    await _tick(db, row)
    assert (row.state, row.outcome) == ("waiting", "added")
    (url, payload, headers), = posted
    assert url == "https://hub.example.test/api/webhooks/orcastra"
    assert payload["requestId"] == row.id and headers["X-API-Key-ID"] == "oak_one"


# ── the cluster changed under a request ────────────────────────────────────────────────────────


async def _register_again(db, cluster):
    await cluster_generations.end_registration(db, cluster)
    db.add(ClusterRegistration(cluster_id=cluster, registration_id=f"reg-{cluster}-again"))
    await db.commit()


async def test_an_approval_for_the_old_registration_is_not_sent(hub) -> None:  # noqa: F811
    db, row = await _approved()
    await _register_again(db, "synced")
    await _tick(db, row)
    assert (row.state, row.reason) == ("failed", "cluster_changed")
    assert hub.sent == []


async def test_nor_is_it_sent_again_by_a_retry(hub) -> None:  # noqa: F811
    db, row = await _approved()
    hub.default = {"status": "processed", "outcome": "refused", "reason": "requester_no_account"}
    await _tick(db, row)
    assert row.state == "failed" and len(hub.sent) == 1
    await _register_again(db, "synced")
    with pytest.raises(HTTPException) as refused:
        await requests.retry(db, user(SYNCED_RUNNER), row.id)
    assert refused.value.detail["error"] == "cluster_changed"
    assert row.state == "expired" and len(hub.sent) == 1


async def test_an_organization_that_left_orcahub_fails_instead_of_waiting(hub) -> None:  # noqa: F811
    db, row = await _approved()
    (await db.get(Organization, SYNCED)).api_key_id = None
    await db.commit()
    await _tick(db, row)
    assert (row.state, row.reason) == ("failed", "not_connected") and hub.sent == []


async def test_an_administrator_cannot_become_the_approver_by_retrying(hub) -> None:  # noqa: F811
    db, row = await _approved()
    hub.default = {"status": "processed", "outcome": "refused", "reason": "approver_not_allowed"}
    await _tick(db, row)
    with pytest.raises(HTTPException) as refused:
        await requests.retry(db, admin(), row.id)
    assert (refused.value.status_code, refused.value.detail["error"]) == (403, "needs_partner")
    assert row.decided_by == SYNCED_RUNNER and row.state == "failed"


async def test_there_is_nothing_to_retry_on_an_answered_request(hub) -> None:  # noqa: F811
    db = await world()
    row = await requests.create(db, user(ASKER), "lab")
    await requests.approve(db, user(RUNNER), row.id, "view")
    with pytest.raises(HTTPException) as refused:
        await requests.retry(db, user(RUNNER), row.id)
    assert refused.value.detail["error"] == "nothing_to_retry"


async def test_closing_a_refused_raise_keeps_view_only_and_the_next_one_is_a_new_event(hub) -> None:  # noqa: F811
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "view")
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "full")
    hub.default = {"status": "processed", "outcome": "refused", "reason": "requester_no_account"}
    await _tick(db, row)
    await requests.decline(db, user(SYNCED_RUNNER), row.id)
    assert (row.state, row.level, row.round) == ("approved", "view", 2)
    assert (await db.execute(select(ClusterViewer.user_email))).scalars().all() == [ASKER]
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "full")
    await _tick(db, row)
    first, second = (payload["eventId"] for _key, payload in hub.sent)
    assert first != second


# ── housekeeping ───────────────────────────────────────────────────────────────────────────────


async def test_housekeeping_takes_only_what_leads_nowhere(hub) -> None:  # noqa: F811
    db = await world()

    def grant(cluster, who, *, org=None, registrant=None, registration=None, request=None):
        return ClusterViewer(cluster_id=cluster, registration_id=registration or f"reg-{cluster}", user_email=who,
                             organization_id=org, registrant=registrant, granted_by=RUNNER, request_id=request)

    def request(key, state, *, level=None, age=0, cluster="lab", who=ASKER, org=None):
        at = _ago(days=age)
        return ClusterAccessRequest(
            id=key, cluster_id=cluster, registration_id=f"reg-{cluster}", requester_email=who, match_code="AB12",
            state=state, level=level, organization_id=org, expires_at=at + 14 * DAY, created_at=at, updated_at=at)

    db.add_all([
        request("behind-a-grant", "approved", level="view", age=120, cluster="alone"),
        request("finished-long-ago", "approved", level="full", age=120),
        request("failed-two-weeks", "failed", level="full", age=15, cluster="synced", org=SYNCED),
        request("failed-today", "failed", level="full", who=STRANGER, cluster="synced", org=SYNCED),
        grant("lab", ASKER, org=LOCAL),
        grant("alone", ASKER, registrant=LONER, request="behind-a-grant"),
        grant("shared", STRANGER, org=SYNCED),
        grant("synced", STRANGER, org=SYNCED, registration="reg-before"),
        grant("alone", STRANGER, registrant="gone@example.test"),
    ])
    await db.commit()

    await sweeper.expire_and_prune(maker(db))

    kept = {(c, w) for c, w in (await db.execute(select(ClusterViewer.cluster_id, ClusterViewer.user_email))).all()}
    assert kept == {("lab", ASKER), ("alone", ASKER)}
    states = dict((await db.execute(select(ClusterAccessRequest.id, ClusterAccessRequest.state))).all())
    assert states == {"behind-a-grant": "approved", "failed-two-weeks": "expired", "failed-today": "failed"}


# ── asking and giving again ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("stale", ["registered-again", "expired"])
async def test_a_request_nobody_can_answer_any_more_does_not_block_a_new_one(hub, stale) -> None:  # noqa: F811
    db = await world()
    first = await requests.create(db, user(ASKER), "lab")
    if stale == "expired":
        first.expires_at = _ago(minutes=1)
        await db.commit()
    else:
        await _register_again(db, "lab")
    second = await requests.create(db, user(ASKER), "lab")
    assert second.id != first.id and second.state == "pending"
    states = dict((await db.execute(select(ClusterAccessRequest.id, ClusterAccessRequest.state))).all())
    assert states == {first.id: "expired", second.id: "pending"}


async def test_view_only_given_again_leaves_one_grant(hub) -> None:  # noqa: F811
    db = await world()
    rows = []
    for _ in range(2):
        row = await requests.create(db, user(ASKER), "lab")
        await requests.approve(db, user(RUNNER), row.id, "view")
        rows.append(row.id)
    assert (await db.execute(select(ClusterViewer.request_id))).scalars().all() == [rows[1]] != [rows[0]]
