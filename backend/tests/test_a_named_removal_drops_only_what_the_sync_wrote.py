"""An integration names the members who left; the sync drops exactly those rows and says what it could not.

The app names a leaver by the address it last sent. Someone there could take the address of a member who
was added in Orcastra, be sent once and drop the address again, so a row somebody added by hand stays.
"""

import pytest
from sqlalchemy import select

from app.models.db_models import OrganizationMember
from app.routers import integrations
from tests.test_a_member_push_needs_an_org_this_key_claimed import (  # noqa: F401
    KEY, OTHER, _legacy_org, _member, _members, _sync, authentik,
)

GONE, STAYS = "gone@example.test", "stays@example.test"


def _leaver(email: str, org: str = "ext-legacy"):
    return _member(email, action="remove", org=org)


async def test_the_deployment_says_it_takes_named_removals() -> None:
    assert "member_removal.v1" in integrations._integration_features()


async def test_a_member_the_sync_wrote_is_dropped_and_repeating_it_is_no_failure(authentik) -> None:  # noqa: F811
    db = await _legacy_org(KEY, {})
    await _sync(db, [_member(GONE), _member(STAYS)])
    result = await _sync(db, [_leaver(GONE)])
    assert (result.members_removed, result.members_remove_failed, result.members_synced) == (1, 0, 0)
    assert await _members(db) == [STAYS]
    result = await _sync(db, [_leaver(GONE)])
    assert (result.members_removed, result.members_remove_failed) == (0, 0)


async def test_a_member_added_by_hand_stays_even_after_the_sync_named_them(authentik) -> None:  # noqa: F811
    db = await _legacy_org(KEY, {})
    db.add(OrganizationMember(organization_id=1, user_email=STAYS, role="partner", invited_by="owner@example.test"))
    await db.commit()
    await _sync(db, [_member(STAYS)])
    result = await _sync(db, [_leaver(STAYS)])
    assert (result.members_removed, result.members_remove_failed) == (0, 0)
    assert await _members(db) == [STAYS]


@pytest.mark.parametrize("owner, org, failed", [
    (KEY, "ext-nowhere", 0),
    (OTHER, "ext-legacy", 1),
    (None, "ext-legacy", 1),
])
async def test_only_a_removal_worth_repeating_counts_as_failed(authentik, owner, org, failed) -> None:  # noqa: F811
    db = await _legacy_org(owner, {GONE: "tenant"})
    result = await _sync(db, [_leaver(GONE, org)])
    assert (result.members_removed, result.members_remove_failed) == (0, failed)


async def test_a_removal_the_database_refused_is_failed(authentik, monkeypatch) -> None:  # noqa: F811
    db = await _legacy_org(KEY, {})
    await _sync(db, [_member(GONE)])

    async def broken(_row) -> None:
        raise RuntimeError("deadlock detected")

    monkeypatch.setattr(db, "delete", broken)
    result = await _sync(db, [_leaver(GONE)])
    assert (result.members_removed, result.members_remove_failed) == (0, 1)
    assert (await db.execute(select(OrganizationMember.user_email))).scalars().all() == [GONE]


async def test_a_buyer_a_purchase_added_leaves_when_orcahub_says_so(authentik) -> None:  # noqa: F811
    """Provisioning is OrcaHub's own word too, and it writes no inviter."""
    db = await _legacy_org(KEY, {})
    db.add(OrganizationMember(organization_id=1, user_email=GONE, role="tenant"))
    await db.commit()
    await _sync(db, [_member(GONE), _member(STAYS)])
    result = await _sync(db, [_leaver(GONE)])
    assert (result.members_removed, result.members_remove_failed) == (1, 0)
    assert await _members(db) == [STAYS]
