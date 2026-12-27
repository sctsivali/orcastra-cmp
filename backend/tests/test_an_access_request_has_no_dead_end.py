"""Whatever happens after an approval, both people can see where it stands and go on from there."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core.view_only import viewer_projects
from app.models.cluster_access_models import ClusterAccessRequest, ClusterViewer
from app.models.db_models import IdentityBinding, OrganizationCluster, OrganizationMember
from app.services.cluster_access import delivery, listing, requests, sweeper
from tests._cluster_access_world import (
    ASKER, LOCAL, OTHER_RUNNER, RUNNER, SECOND, SYNCED, SYNCED_RUNNER, admin, maker, user, world,
)
from tests.test_an_approval_reaches_orcahub_or_says_it_did_not import _approved, _arrives, _tick, hub  # noqa: F401

REFUSED = {"status": "processed", "outcome": "refused", "reason": "requester_no_account"}


async def _error(call):
    with pytest.raises(HTTPException) as caught:
        await call
    return caught.value.status_code, caught.value.detail["error"]


async def _states(db):
    return dict((await db.execute(select(ClusterAccessRequest.id, ClusterAccessRequest.state))).all())


async def _housekeeping(db):
    await sweeper.expire_and_prune(maker(db))


async def _viewed(cluster, runner):
    db = await world()
    row = await requests.create(db, user(ASKER), cluster)
    await requests.approve(db, user(runner), row.id, "view")
    return db, row


# ── somebody who may look asks for more ────────────────────────────────────────────────────────


@pytest.mark.parametrize("cluster, runner", [("synced", SYNCED_RUNNER), ("lab", RUNNER)])
async def test_a_viewer_who_asked_again_is_answered_on_the_new_request(hub, cluster, runner) -> None:  # noqa: F811
    db, first = await _viewed(cluster, runner)
    second = await requests.create(db, user(ASKER), cluster)
    shown = await listing.to_answer(db, user(runner))
    assert [(r.id, r.has_view_only) for r in shown.requests] == [(second.id, True)]
    assert [v.request_id for v in shown.viewers] == [None], "one place to give Full Access, not two"
    assert await _error(requests.approve(db, user(runner), first.id, "full")) == (409, "asked_again")
    await requests.approve(db, user(runner), second.id, "full")
    assert second.state == ("delivering" if cluster == "synced" else "approved")


async def test_the_button_comes_back_when_the_new_request_is_declined(hub) -> None:  # noqa: F811
    db, first = await _viewed("lab", RUNNER)
    second = await requests.create(db, user(ASKER), "lab")
    await requests.decline(db, user(RUNNER), second.id)
    assert [v.request_id for v in (await listing.to_answer(db, user(RUNNER))).viewers] == [first.id]
    await requests.approve(db, user(RUNNER), first.id, "full")
    assert first.state == "approved" and first.level == "full"


# ── OrcaHub could not even be asked ────────────────────────────────────────────────────────────


def _keys(monkeypatch, *usable):
    async def creds(_org, _keys=()):
        for key in usable:
            yield {"api_key_id": key, "api_key_secret": "s", "app_url": "https://hub.example.test"}

    monkeypatch.setattr(delivery, "orcahub_credentials_in_turn", creds)


async def test_without_a_usable_key_the_page_says_so_at_once_and_it_is_sent_later(hub, monkeypatch) -> None:  # noqa: F811
    db, row = await _approved()
    _keys(monkeypatch)
    await _tick(db, row)
    assert (row.state, row.reason) == ("delivering", "no_usable_key") and hub.sent == []
    _keys(monkeypatch, "oak_one")
    await _tick(db, row)
    assert (row.state, row.reason) == ("waiting", None)


async def test_after_a_day_without_a_usable_key_that_is_the_reason_given(hub, monkeypatch) -> None:  # noqa: F811
    db, row = await _approved()
    _keys(monkeypatch)
    await _tick(db, row)
    await _tick(db, row, after=timedelta(hours=25))
    assert (row.state, row.reason) == ("failed", "no_usable_key") and hub.sent == []


@pytest.mark.parametrize("answer", [{"status": "processed", "outcome": "refused", "reason": "organization_mismatch"}, 401])
async def test_a_wrong_key_is_final_only_when_every_key_was_tried(hub, monkeypatch, answer) -> None:  # noqa: F811
    db, row = await _approved()
    hub.by_key["oak_one"] = answer
    _keys(monkeypatch, "oak_one")
    await _tick(db, row)
    assert row.state == "delivering", "the other owner key could not be read, and may be the right one"
    _keys(monkeypatch, "oak_one", "oak_two")
    await _tick(db, row)
    assert (row.state, row.reason) == ("waiting", None)


# ── the member arrives another way ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("start", ["failed", "pending"])
async def test_somebody_who_got_in_another_way_is_told_so(hub, start) -> None:  # noqa: F811
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    if start == "failed":
        await requests.approve(db, user(SYNCED_RUNNER), row.id, "full")
        hub.default = REFUSED
        await _tick(db, row)
        assert row.state == "failed"
    await _arrives(db)
    await sweeper.settle_arrivals(maker(db))
    await db.refresh(row)
    assert (row.state, row.level, row.organization_id, row.reason) == ("approved", "full", SYNCED, None)
    (mine,) = (await listing.mine(db, user(ASKER))).requests
    assert (mine.state, mine.level, mine.organization_name) == ("approved", "full", "Synced Team")


async def test_a_lower_row_leaves_the_request_open(hub) -> None:  # noqa: F811
    db = await world()
    row = await requests.create(db, user(ASKER), "synced")
    await _arrives(db, "tenant")
    await sweeper.settle_arrivals(maker(db))
    await db.refresh(row)
    assert row.state == "pending"


# ── the cluster goes to somebody else ──────────────────────────────────────────────────────────


async def _handed_over(db):
    binding = (await db.execute(
        select(OrganizationCluster).where(OrganizationCluster.cluster_id == "synced"))).scalar_one()
    binding.organization_id, binding.registered_by = SECOND, OTHER_RUNNER
    await db.commit()


@pytest.mark.parametrize("by", ["asking-again", "housekeeping"])
async def test_an_approval_of_whoever_no_longer_has_the_cluster_ends(hub, by) -> None:  # noqa: F811
    db, row = await _approved()
    hub.default = REFUSED
    await _tick(db, row)
    await _handed_over(db)
    if by == "housekeeping":
        await _housekeeping(db)
        assert (await _states(db))[row.id] == "expired"
    second = await requests.create(db, user(ASKER), "synced")
    assert second.id != row.id
    shown = await listing.to_answer(db, user(OTHER_RUNNER))
    assert [r.id for r in shown.requests] == [second.id]


async def test_an_approval_under_way_is_not_sent_for_a_cluster_they_no_longer_have(hub) -> None:  # noqa: F811
    db, row = await _approved()
    await _handed_over(db)
    await _tick(db, row)
    assert (row.state, row.reason) == ("failed", "cluster_changed") and hub.sent == []


# ── View Only behind a raise ───────────────────────────────────────────────────────────────────


async def test_an_address_that_changed_hands_loses_view_only_too(hub) -> None:  # noqa: F811
    db, row = await _viewed("lab", RUNNER)
    assert await viewer_projects(db, ASKER)
    (await db.execute(select(IdentityBinding))).scalar_one().subject = "somebody-else"
    await db.commit()
    assert await _error(requests.approve(db, user(RUNNER), row.id, "full")) == (409, "identity_changed")
    assert await viewer_projects(db, ASKER) == {}


async def test_two_weeks_after_a_failed_raise_view_only_can_still_be_raised(hub) -> None:  # noqa: F811
    db, row = await _viewed("synced", SYNCED_RUNNER)
    await requests.approve(db, user(SYNCED_RUNNER), row.id, "full")
    hub.default = REFUSED
    await _tick(db, row)
    row.updated_at = datetime.now(timezone.utc) - timedelta(days=15)
    await db.commit()
    await _housekeeping(db)
    await db.refresh(row)
    assert (row.state, row.level, row.round) == ("approved", "view", 2)
    assert [v.request_id for v in (await listing.to_answer(db, user(SYNCED_RUNNER))).viewers] == [row.id]
    assert [r.level for r in (await listing.mine(db, user(ASKER))).requests] == ["view"]


# ── closing while OrcaHub is being told ────────────────────────────────────────────────────────


async def test_a_request_cannot_be_closed_while_it_is_being_sent(hub, monkeypatch) -> None:  # noqa: F811
    db, row = await _approved()
    seen = []
    post = hub.post

    async def _closing(creds, payload):
        seen.append(await _error(requests.decline(db, user(SYNCED_RUNNER), row.id)))
        return await post(creds, payload)

    monkeypatch.setattr(delivery, "_post_signed", _closing)
    await _tick(db, row)
    assert seen == [(409, "being_sent")]
    assert (row.state, row.outcome) == ("waiting", "added")
    await requests.decline(db, user(SYNCED_RUNNER), row.id)
    assert row.state == "declined"


@pytest.mark.parametrize("typed", ["", "a\x00b", "\x00", "a b", "a/b", "../a", "<b>", "\u202eabc", "ａｂｃ", "a" * 64])
def test_an_id_no_registration_would_take_is_refused_before_the_database(typed: str) -> None:
    """Postgres stores no NUL, so one that got through was a 500."""
    from pydantic import ValidationError

    from app.routers.cluster_access import AskForAccess

    with pytest.raises(ValidationError):
        AskForAccess(cluster_id=typed)
    AskForAccess(cluster_id="Jkt-edge_01.a")
