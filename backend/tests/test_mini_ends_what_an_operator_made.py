"""Revoking, deleting or lowering an operator ends what their role gave them, for good.

API keys and cluster certificates act without a sign-in, and a View Only or an open request follows
the address. A certificate that no longer signs in stops none of them.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core.rbac import Role
from app.editions.mini.routers import operators
from app.models.access_ending_models import EVERYTHING, WAITING, AccessEnding
from app.models.cluster_access_models import FULL, VIEW, ClusterAccessRequest, ClusterViewer
from app.models.db_models import OrganizationMember
from app.services import ended_access, maker_rights
from app.services.cluster_access import requests, role_ended
from tests._cluster_access_world import ADMIN, ASKER, LOCAL, RUNNER, STRANGER, SYNCED, TENANT
from tests._mini_world import identity, mini, user, uuid_of, world  # noqa: F401


@pytest.fixture
def record(monkeypatch: pytest.MonkeyPatch) -> Dict[str, List[Any]]:
    seen: Dict[str, List[Any]] = {"events": [], "access": [], "kicked": []}

    async def security_event(action: str, **fields: Any) -> str:
        seen["events"].append((action, fields.get("details")))
        return "evt"

    monkeypatch.setattr(operators, "security_event", security_event)
    monkeypatch.setattr(role_ended.activity_logger, "log_activity", lambda **row: seen["access"].append(row))
    monkeypatch.setattr(ended_access, "kick", lambda email=None: seen["kicked"].append(email))
    return seen


def _request(cluster: str, state: str, who: str = ASKER, **row: Any) -> ClusterAccessRequest:
    return ClusterAccessRequest(**{
        "id": f"{cluster}-{state}-{who[:3].lower()}", "cluster_id": cluster, "registration_id": f"reg-{cluster}",
        "requester_email": who, "match_code": "K7 A4", "state": state,
        "expires_at": datetime.now(timezone.utc) + timedelta(days=14), **row,
    })


async def _holdings(db: Any) -> None:
    """An open request and a View Only of the asker, and the same of somebody else."""
    db.add_all([
        _request("alone", "pending"), _request("lab", "approved", level=VIEW, organization_id=LOCAL),
        _request("synced", "approved", level=FULL, organization_id=SYNCED),
        _request("alone", "pending", STRANGER),
    ])
    db.add_all([
        ClusterViewer(cluster_id="lab", registration_id="reg-lab", user_email=who, organization_id=LOCAL,
                      registrant=None, granted_by=RUNNER)
        for who in (ASKER, STRANGER)
    ])
    await db.commit()


async def _revoke(db: Any, email: str, by: Any) -> None:
    await operators.update_operator(uuid_of(email), operators.UpdateRequest(status="revoked"), by, db)


async def _delete(db: Any, email: str, by: Any) -> None:
    await operators.delete_operator(uuid_of(email), by, db)


async def _make_tenant(db: Any, email: str, by: Any) -> None:
    await operators.update_operator(uuid_of(email), operators.UpdateRequest(role="tenant"), by, db)


async def _states(db: Any) -> Dict[str, tuple]:
    rows = (await db.execute(select(ClusterAccessRequest).execution_options(populate_existing=True))).scalars().all()
    return {row.id: (row.state, row.reason) for row in rows}


async def _endings(db: Any) -> List[tuple]:
    rows = (await db.execute(select(AccessEnding))).scalars().all()
    return [(row.user_email, row.cluster_id, row.organization_id, row.requested_by, row.state) for row in rows]


@pytest.mark.parametrize("take", [_revoke, _delete, _make_tenant])
async def test_it_ends_requests_view_only_keys_and_certificates(mini, record, take) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _holdings(db)
    await take(db, ASKER, user(ADMIN))
    assert await _states(db) == {
        "alone-pending-ask": ("expired", "role_ended"), "lab-approved-ask": ("expired", "role_ended"),
        "synced-approved-ask": ("approved", None), "alone-pending-str": ("pending", None),
    }
    assert (await db.execute(select(ClusterViewer.user_email))).scalars().all() == [STRANGER]
    assert await _endings(db) == [(ASKER.lower(), EVERYTHING, None, ADMIN, WAITING)]
    assert record["kicked"] == [ASKER.lower()], "the sweep starts now, not at its next tick"
    assert {row["action"] for row in record["access"]} == {"cluster.access.remove", "cluster.access.decline"}
    assert await maker_rights.role_now(ASKER.lower()) == Role.TENANT, "the sweep reads somebody who can make nothing"


async def test_a_view_only_without_a_request_behind_it_ends_too(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    db.add(ClusterViewer(cluster_id="lab", registration_id="reg-lab", user_email=ASKER, organization_id=LOCAL,
                         registrant=None, granted_by=RUNNER))
    await db.commit()
    await _revoke(db, ASKER, user(ADMIN))
    assert (await db.execute(select(ClusterViewer.user_email))).scalars().all() == []


@pytest.mark.parametrize("change", [{"status": "active"}, {"status": "revoked"}, {"role": "partner"}])
async def test_a_deleted_operator_is_restored_before_anything_else(mini, record, change) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _delete(db, ASKER, user(ADMIN))
    with pytest.raises(HTTPException) as refused:
        await operators.update_operator(uuid_of(ASKER), operators.UpdateRequest(**change), user(ADMIN), db)
    assert refused.value.status_code == 409 and "Restore" in refused.value.detail
    assert (await identity(db, ASKER)).status == "deleted"


async def test_nothing_comes_back_when_they_are_reactivated(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _holdings(db)
    await _revoke(db, ASKER, user(ADMIN))
    await operators.update_operator(uuid_of(ASKER), operators.UpdateRequest(status="active"), user(ADMIN), db)
    assert (await identity(db, ASKER)).status == "active"
    assert (await db.execute(select(ClusterViewer.user_email))).scalars().all() == [STRANGER]
    assert (await _states(db))["alone-pending-ask"] == ("expired", "role_ended")
    assert len(await _endings(db)) == 1 and record["kicked"] == [ASKER.lower()], "reactivating ends nothing more"
    assert (await requests.create(db, user(ASKER), "alone")).state == "pending", "they may ask again"


async def test_an_administrator_made_a_partner_keeps_requests_and_loses_what_a_partner_could_not_make(
    mini, record,  # noqa: F811
) -> None:
    mini["db"] = db = await world()
    db.add(_request("alone", "pending", "second@example.test"))
    await db.commit()
    await operators.update_operator("uuid-second-admin", operators.UpdateRequest(role="partner"), user(ADMIN), db)
    assert await _states(db) == {"alone-pending-sec": ("pending", None)}
    assert await _endings(db) == [("second@example.test", EVERYTHING, None, ADMIN, WAITING)]


@pytest.mark.parametrize("change", [
    operators.UpdateRequest(role="admin"), operators.UpdateRequest(display_name="New Name"),
    operators.UpdateRequest(role="partner"), operators.UpdateRequest(status="active"),
])
async def test_a_change_that_takes_nothing_away_ends_nothing(mini, record, change) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _holdings(db)
    before = await _states(db)
    await operators.update_operator(uuid_of(ASKER), change, user(ADMIN), db)
    assert await _states(db) == before and await _endings(db) == [] and record["kicked"] == []


async def test_a_partner_who_revokes_their_tenant_ends_what_the_tenant_made(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _revoke(db, TENANT, user(RUNNER))
    assert await _endings(db) == [(TENANT, EVERYTHING, None, RUNNER, WAITING)]


async def test_a_refused_change_ends_nothing(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _holdings(db)
    for who, by in ((ASKER, RUNNER), (ADMIN, RUNNER)):
        with pytest.raises(HTTPException) as refused:
            await _revoke(db, who, user(by))
        assert refused.value.status_code == 404
    assert await _endings(db) == [] and record["events"] == [] and record["kicked"] == []


async def test_the_membership_stays_so_a_reactivated_operator_finds_their_organizations(mini, record) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _revoke(db, RUNNER, user(ADMIN))
    row = (await db.execute(select(OrganizationMember.role).where(OrganizationMember.user_email == RUNNER))).scalars().all()
    assert row == ["partner"]


async def test_the_list_of_what_has_not_ended_is_scoped_to_the_organizations_of_a_partner(mini, record) -> None:  # noqa: F811
    from app.editions.mini.routers import operator_access

    mini["db"] = db = await world()
    moment = datetime.now(timezone.utc)
    db.add_all([
        AccessEnding(cluster_id=cluster, user_email=ASKER.lower(), organization_id=org, requested_by=ADMIN,
                     requested_at=moment, state=WAITING, reason="cluster_unreachable", attempts=1)
        for cluster, org in (("lab", LOCAL), ("shared", 3), ("alone", None))
    ])
    await db.commit()
    everything = await operator_access.list_ended_access(user(ADMIN), db)
    assert sorted(name for entry in everything for name in entry.clusters) == ["alone", "lab", "shared"]
    theirs = await operator_access.list_ended_access(user(RUNNER), db)
    assert [entry.clusters for entry in theirs] == [["lab"]]
