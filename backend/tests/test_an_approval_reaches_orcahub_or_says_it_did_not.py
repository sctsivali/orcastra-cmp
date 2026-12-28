"""An approval for an organization OrcaHub manages is delivered until it is true, or says why it is not.

A 200 is not success: a disabled receiver and a bare replay answer 200 with nothing applied. Only the
member row OrcaHub's roster push writes completes the request.
"""

import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.safe_http import SafeHTTPError
from app.models.cluster_access_models import ClusterAccessRequest, ClusterViewer
from app.models.db_models import IdentityBinding, OrganizationMember
from app.models.member_removal_models import TAKEN, MemberRemoval
from app.services.cluster_access import delivery, requests, sweeper
from tests._cluster_access_world import ASKER, ISSUER, SYNCED, SYNCED_RUNNER, maker, user, world


class OrcaHub:
    """Answers per key id: a dict body, or a status to fail with."""

    def __init__(self) -> None:
        self.by_key = {}
        self.default = {"status": "processed", "outcome": "added", "memberEmail": ASKER, "role": "PARTNER",
                        "rosterPush": "scheduled"}
        self.sent = []

    async def post(self, creds, payload):
        self.sent.append((creds["api_key_id"], payload))
        answer = self.by_key.get(creds["api_key_id"], self.default)
        if isinstance(answer, int):
            raise SafeHTTPError(f"the app answered {answer}", status_code=answer)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer).encode() if isinstance(answer, dict) else answer


@pytest.fixture
def hub(monkeypatch):
    hub = OrcaHub()

    async def creds(_org, keys=()):
        for key in dict.fromkeys(["oak_one", *keys]):
            yield {"api_key_id": key, "api_key_secret": "s", "app_url": "https://hub.example.test"}

    monkeypatch.setattr(delivery, "orcahub_credentials_in_turn", creds)
    monkeypatch.setattr(delivery, "_post_signed", hub.post)
    monkeypatch.setattr(sweeper, "kick", lambda: None)
    for module in (requests, sweeper):
        monkeypatch.setattr(module.activity_logger, "log_activity", lambda **kw: None)
    return hub


async def _approved():
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "full")
    return db, row


async def _tick(db, row, *, after=timedelta(0)):
    """One sweep, `after` this much time: the row is made due rather than the clock moved."""
    if row.next_attempt_at is not None:
        row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    for field in ("decided_at", "delivered_at", "invitation_expires_at"):
        value = getattr(row, field)
        if value is not None and after:
            setattr(row, field, value - after)
    await db.commit()
    await sweeper.sweep_once(maker(db))


async def _arrives(db, role="partner"):
    db.add(OrganizationMember(organization_id=SYNCED, user_email=ASKER, role=role, invited_by="orcahub-sync"))
    await db.commit()


async def test_the_event_names_the_organization_and_both_people(hub) -> None:
    db, row = await _approved()
    await _tick(db, row)
    key, payload = hub.sent[0]
    assert key == "oak_one"
    assert payload == {
        "eventId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"orcastra-cluster-access:{row.id}:ext-2:1")),
        "eventType": "cluster.access_approved",
        "occurredAt": payload["occurredAt"],
        "orcastraClusterId": "synced",
        "organizationExternalId": "ext-2",
        "requestId": row.id,
        "requesterEmail": ASKER,
        "approverEmail": SYNCED_RUNNER,
        "role": "PARTNER",
    }


async def test_added_waits_for_the_member_row_and_only_that_completes_it(hub) -> None:
    db, row = await _approved()
    await _tick(db, row)
    assert (row.state, row.outcome, row.roster_push) == ("waiting", "added", "scheduled")
    await _tick(db, row)
    assert row.state == "waiting" and len(hub.sent) == 1, "waiting does not send again"
    await _arrives(db)
    await _tick(db, row)
    assert row.state == "approved" and row.next_attempt_at is None


async def test_a_lower_row_does_not_complete_it(hub) -> None:
    db, row = await _approved()
    await _tick(db, row)
    await _arrives(db, "tenant")
    await _tick(db, row)
    assert row.state == "waiting"


async def test_completing_ends_the_view_only_grant(hub) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "view")
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "full")
    await _tick(db, row)
    assert len((await db.execute(select(ClusterViewer))).scalars().all()) == 1, "they keep looking while OrcaHub works"
    await _arrives(db)
    await _tick(db, row)
    assert row.state == "approved"
    assert (await db.execute(select(ClusterViewer))).scalars().all() == []


@pytest.mark.parametrize("answer", [
    {"status": "disabled"},
    {"status": "already_processed"},
    {"status": "in_progress"},
    {"status": "processed"},
    {"status": "processed", "outcome": "welcomed", "role": "PARTNER"},
    {"status": "processed", "outcome": "added", "memberEmail": ASKER},
    {"outcome": "added", "memberEmail": ASKER, "role": "PARTNER"},
    b"<html>", b"[]", b"",
    429, 500, 503, 404, 302, SafeHTTPError("timed out"), RuntimeError("boom"),
], ids=str)
async def test_anything_but_an_explicit_outcome_is_sent_again(hub, answer) -> None:
    hub.default = answer
    db, row = await _approved()
    await _tick(db, row)
    assert (row.state, row.attempts, row.outcome) == ("delivering", 1, None)
    assert row.next_attempt_at is not None
    first = hub.sent[-1][1]["eventId"]
    await _tick(db, row)
    assert hub.sent[-1][1]["eventId"] == first, "a retry is the same event"
    await _tick(db, row, after=timedelta(hours=25))
    assert (row.state, row.reason) == ("failed", "not_delivered")


async def test_the_wrong_owner_key_is_followed_by_the_next_one(hub) -> None:
    hub.by_key["oak_one"] = {"status": "processed", "outcome": "refused", "reason": "organization_mismatch"}
    db, row = await _approved()
    await _tick(db, row)
    assert [key for key, _ in hub.sent] == ["oak_one", "oak_two"]
    assert hub.sent[0][1]["eventId"] == hub.sent[1][1]["eventId"]
    assert row.state == "waiting"


@pytest.mark.parametrize("answer, reason", [
    ({"status": "processed", "outcome": "refused", "reason": "organization_mismatch"}, "organization_mismatch"),
    (401, "signature_refused"),
])
async def test_when_no_key_is_accepted_it_fails(hub, answer, reason) -> None:
    hub.default = answer
    db, row = await _approved()
    await _tick(db, row)
    assert (row.state, row.reason) == ("failed", reason) and len(hub.sent) == 2


async def test_one_key_that_cannot_answer_keeps_it_open(hub) -> None:
    hub.by_key = {"oak_one": 401, "oak_two": 503}
    db, row = await _approved()
    await _tick(db, row)
    assert row.state == "delivering"


@pytest.mark.parametrize("answer, reason", [
    ({"status": "processed", "outcome": "refused", "reason": "approver_not_allowed"}, "approver_not_allowed"),
    ({"status": "processed", "outcome": "refused", "reason": "organization_unavailable"}, "organization_unavailable"),
    ({"status": "processed", "outcome": "refused", "reason": "<b>banned</b>"}, "requester_not_eligible"),
    ({"status": "processed", "outcome": "already_member", "memberEmail": ASKER, "role": "TENANT"}, "lower_role"),
    ({"status": "processed", "outcome": "invited", "memberEmail": ASKER, "role": "TENANT"}, "lower_invitation"),
    ({"status": "processed", "outcome": "added", "memberEmail": ASKER.upper(), "role": "PARTNER"}, "email_case"),
    ({"status": "processed", "outcome": "added", "memberEmail": "other@x.test", "role": "PARTNER"}, "email_case"),
    (400, "not_supported"),
])
async def test_a_final_answer_that_gives_nothing_is_a_failure_with_a_reason(hub, answer, reason) -> None:
    hub.default = answer
    db, row = await _approved()
    await _tick(db, row)
    assert (row.state, row.reason, row.next_attempt_at) == ("failed", reason, None)


async def _failed_with(hub, answer):
    hub.default = answer
    db, row = await _approved()
    await _tick(db, row)
    return db, row


@pytest.mark.parametrize("answer, grows", [
    ({"status": "processed", "outcome": "refused", "reason": "approver_not_allowed"}, True),
    ({"status": "processed", "outcome": "already_member", "memberEmail": ASKER, "role": "TENANT"}, True),
    ({"status": "processed", "outcome": "invited", "memberEmail": ASKER, "role": "TENANT"}, True),
    # Never stored by OrcaHub, or never understood: the same event starts clean.
    ({"status": "processed", "outcome": "refused", "reason": "organization_mismatch"}, False),
    (400, False),
])
async def test_retry_is_a_new_event_only_after_a_stored_answer(hub, answer, grows) -> None:
    db, row = await _failed_with(hub, answer)
    await requests.retry(db, user(SYNCED_RUNNER), row.id)
    assert (row.state, row.round, row.reason) == ("delivering", 2 if grows else 1, None)


async def test_an_invitation_waits_until_it_is_accepted_or_expires(hub) -> None:
    expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
    hub.default = {"status": "processed", "outcome": "invited", "memberEmail": ASKER, "role": "PARTNER",
                   "expiresAt": expires}
    db, row = await _approved()
    await _tick(db, row)
    assert (row.state, row.outcome) == ("waiting", "invited") and row.invitation_expires_at
    await _tick(db, row, after=timedelta(days=3))
    assert row.state == "waiting"
    await _tick(db, row, after=timedelta(days=5))
    assert (row.state, row.reason) == ("failed", "invitation_expired")
    await requests.retry(db, user(SYNCED_RUNNER), row.id)
    assert row.round == 2


async def test_a_waiting_invitation_can_be_sent_again_as_a_new_event(hub) -> None:
    hub.default = {"status": "processed", "outcome": "invited", "memberEmail": ASKER, "role": "PARTNER"}
    db, row = await _approved()
    await _tick(db, row)
    await requests.retry(db, user(SYNCED_RUNNER), row.id)
    assert (row.state, row.round) == ("delivering", 2), "a cancelled invitation is replaced"


async def test_a_member_row_that_never_comes_can_be_nudged_with_the_same_event_and_then_fails(hub) -> None:
    db, row = await _approved()
    await _tick(db, row)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as early:
        await requests.retry(db, user(SYNCED_RUNNER), row.id)
    assert early.value.detail["error"] == "still_waiting"
    row.delivered_at = row.delivered_at - timedelta(minutes=61)
    await db.commit()
    await requests.retry(db, user(SYNCED_RUNNER), row.id)
    assert (row.state, row.round) == ("delivering", 1)
    await _tick(db, row)
    await _tick(db, row, after=timedelta(hours=25))
    assert (row.state, row.reason) == ("failed", "member_not_arrived")


async def test_a_waiting_request_can_be_closed(hub) -> None:
    db, row = await _approved()
    await _tick(db, row)
    await requests.decline(db, user(SYNCED_RUNNER), row.id)
    assert row.state == "declined"
    await _tick(db, row)
    assert row.state == "declined"


async def test_an_address_taken_by_another_account_is_not_sent(hub) -> None:
    db, row = await _approved()
    bound = (await db.execute(select(IdentityBinding))).scalar_one()
    bound.subject = "somebody-else"
    await db.commit()
    await _tick(db, row)
    assert hub.sent == [] and (row.state, row.reason) == ("failed", "identity_changed")


async def test_somebody_removed_after_the_approval_is_not_added_until_a_partner_asks_again(hub) -> None:
    hub.default = 503
    db, row = await _approved()
    await _tick(db, row)
    db.add(MemberRemoval(organization_id=row.organization_id, user_email=ASKER.upper(), requested_by="x",
                         requested_at=datetime.now(timezone.utc)))
    await db.commit()
    hub.sent.clear()
    await _tick(db, row)
    assert (row.state, row.reason, hub.sent) == ("failed", "removed", [])

    hub.default = OrcaHub().default
    await requests.retry(db, user(SYNCED_RUNNER), row.id)
    assert await db.scalar(select(MemberRemoval.id)) is None, "the partner wants them in the organization"
    await _tick(db, row)
    assert row.state == "waiting" and len(hub.sent) == 1


async def test_retrying_after_a_removal_is_a_new_event_even_when_orcahub_had_added_them(hub) -> None:
    """OrcaHub stored "added", so the same event would only repeat that and add nobody."""
    db, row = await _approved()
    await _tick(db, row)
    before, moment = row.round, datetime.now(timezone.utc)
    db.add(MemberRemoval(organization_id=row.organization_id, user_email=ASKER, requested_by="x", state=TAKEN,
                         requested_at=moment, settled_at=moment))
    await db.commit()
    await _tick(db, row)
    assert (row.outcome, row.reason) == ("added", "removed")
    await requests.retry(db, user(SYNCED_RUNNER), row.id)
    assert row.round == before + 1


async def test_an_approval_after_the_removal_ends_its_wait(hub) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    org_id = await db.scalar(select(OrganizationMember.organization_id).where(OrganizationMember.user_email == SYNCED_RUNNER))
    db.add(MemberRemoval(organization_id=org_id, user_email=ASKER, requested_by="x",
                         requested_at=datetime.now(timezone.utc)))
    await db.commit()
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "full")
    assert await db.scalar(select(MemberRemoval.id)) is None
    await _tick(db, row)
    assert row.state == "waiting"


async def test_a_row_another_worker_holds_is_left_alone(hub) -> None:
    db, row = await _approved()
    row.locked_by, row.lease_until = "elsewhere:1", datetime.now(timezone.utc) + timedelta(minutes=2)
    await _tick(db, row)
    assert hub.sent == []
    row.lease_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    await _tick(db, row)
    assert len(hub.sent) == 1, "a worker that died does not strand it"


async def test_old_pending_requests_expire_and_old_finished_ones_go(hub) -> None:
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db.commit()
    await sweeper.expire_and_prune(maker(db))
    await db.refresh(row)
    assert row.state == "expired"
    row.created_at = datetime.now(timezone.utc) - timedelta(days=120)
    await db.commit()
    await sweeper.expire_and_prune(maker(db))
    assert (await db.execute(select(ClusterAccessRequest))).scalars().all() == []
