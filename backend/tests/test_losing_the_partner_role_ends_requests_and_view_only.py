"""Taking somebody's Partner role in User Groups ends their open requests and every View Only.

Both follow the address, so they used to sleep behind the missing role and open the cluster again as
soon as the role was given back, with nobody deciding.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

from app.core.rbac import Role
from app.editions import Edition, use_edition
from app.models.access_ending_models import AccessEnding
from app.models.cluster_access_models import FULL, VIEW, ClusterAccessRequest, ClusterViewer
from app.models.db_models import OrganizationMember
from app.routers import user_groups
from app.services import ended_access, maker_rights
from app.services.cluster_access import listing, requests, role_ended, sweeper
from tests._cluster_access_world import ASKER, LOCAL, RUNNER, SECOND, STRANGER, SYNCED, admin, maker, user, world
from tests.test_a_member_push_names_its_organization import hub  # noqa: F401
from tests.test_a_removal_is_kept_until_orcahub_takes_it import authentik  # noqa: F401


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []

    def keep(**row: Any) -> None:
        if row["action"].startswith("cluster.access."):
            rows.append(row)

    monkeypatch.setattr(role_ended.activity_logger, "log_activity", keep)
    return rows


def _request(cluster: str, state: str, who: str = ASKER, **row: Any) -> ClusterAccessRequest:
    return ClusterAccessRequest(**{
        "id": f"{cluster}-{state}-{who[:3]}", "cluster_id": cluster, "registration_id": f"reg-{cluster}",
        "requester_email": who, "match_code": "K7 A4", "state": state,
        "expires_at": datetime.now(timezone.utc) + timedelta(days=14), **row,
    })


def _grant(cluster: str, org: int, request: Any = None, who: str = ASKER) -> ClusterViewer:
    return ClusterViewer(cluster_id=cluster, registration_id=f"reg-{cluster}", user_email=who, organization_id=org,
                         registrant=None, granted_by=RUNNER, request_id=request)


async def _removed(db: Any) -> None:
    # Letter case differs between the list and the token often enough.
    await user_groups.remove_user_from_all(ASKER.upper(), admin(), db)


async def _made_a_tenant(db: Any) -> None:
    # Not validated: the request model takes no address of a reserved domain.
    body = user_groups.AssignRoleRequest.model_construct(
        user_email=ASKER.lower(), role="tenant", organization_id=SECOND)
    await user_groups.assign_user_role(body, admin(), db)


async def test_a_request_that_arrived_while_the_role_was_being_taken_ends_too(hub, authentik, audits, monkeypatch) -> None:  # noqa: F811
    """A session that was still open asked after the requests had been read, and one was even answered."""
    db = await world()
    await _made_a_tenant(db)
    db.add_all([_request("alone", "pending"), _request("lab", "approved", level=VIEW, organization_id=LOCAL),
                _request("alone", "pending", STRANGER)])
    await db.commit()
    db.add_all([_grant("lab", LOCAL, f"lab-approved-{ASKER[:3]}"), _grant("lab", LOCAL, None, STRANGER)])
    await db.commit()
    stores = ended_access._Stores(vault=None, keys=[], certificates=[], complete=True)
    monkeypatch.setattr(ended_access, "_read_stores", lambda: stores)

    async def answers(state: Optional[Role]) -> None:
        async def role_now(_email: str) -> Optional[Role]:
            return state
        monkeypatch.setattr(maker_rights, "role_now", role_now)
        await db.execute(update(AccessEnding).values(state="waiting", next_attempt_at=ended_access.now(), lease_until=None))
        await db.commit()
        await ended_access.sweep(maker(db))

    monkeypatch.setattr(ended_access, "_suspend_own_add_ons", _nothing_to_do)
    for state in (None, Role.PARTNER):
        await answers(state)
        assert (await _states(db))[f"alone-pending-{ASKER[:3]}"] == ("pending", None), "the change of role did not go through"
    await answers(Role.TENANT)
    assert await _states(db) == {
        f"alone-pending-{ASKER[:3]}": ENDED, f"lab-approved-{ASKER[:3]}": ENDED, f"alone-pending-{STRANGER[:3]}": ("pending", None),
    }
    assert (await db.execute(select(ClusterViewer.user_email))).scalars().all() == [STRANGER]
    assert {row["action"] for row in audits} == {"cluster.access.remove", "cluster.access.decline"}


async def test_what_they_were_given_after_the_role_came_back_stays(hub, authentik, audits, monkeypatch) -> None:  # noqa: F811
    db = await world()
    await _made_a_tenant(db)
    taken = ended_access.now()
    db.add_all([
        _request("alone", "pending", created_at=taken - timedelta(seconds=1)),
        _request("lab", "approved", level=VIEW, organization_id=LOCAL, created_at=taken + timedelta(minutes=5)),
    ])
    await db.commit()
    db.add(_grant("lab", LOCAL, f"lab-approved-{ASKER[:3]}"))
    await db.commit()

    async def role_now(_email: str) -> Role:
        return Role.PARTNER

    async def lowest_role_since(_email: str, since: datetime) -> Optional[Role]:
        return Role.TENANT if since <= taken else None

    monkeypatch.setattr(maker_rights, "role_now", role_now)
    use_edition(Edition(name="other", lowest_role_since=lowest_role_since))
    try:
        lost = SimpleNamespace(email=ASKER.lower(), requested_at=taken - timedelta(seconds=2))
        assert (await ended_access._end_late_requests(maker(db), lost)).state == "done"
    finally:
        use_edition(None)
    assert await _states(db) == {f"alone-pending-{ASKER[:3]}": ENDED, f"lab-approved-{ASKER[:3]}": ("approved", None)}
    assert (await db.execute(select(ClusterViewer.cluster_id))).scalars().all() == ["lab"]


async def _nothing_to_do(*_args: Any) -> Any:
    return ended_access._Outcome("done")


async def _states(db: Any) -> Dict[str, tuple]:
    rows = (await db.execute(select(ClusterAccessRequest).execution_options(populate_existing=True))).scalars().all()
    return {row.id: (row.state, row.reason) for row in rows}


ENDED = ("expired", "role_ended")


@pytest.mark.parametrize("take_the_role", [_removed, _made_a_tenant])
async def test_every_open_request_and_view_only_ends(hub, authentik, audits, take_the_role) -> None:  # noqa: F811
    db = await world()
    db.add_all([
        _request("lab", "approved", level=VIEW, organization_id=LOCAL),
        _request("alone", "pending"),
        _request("synced", "delivering", level=FULL, organization_id=SYNCED, locked_by="another-worker",
                 lease_until=datetime.now(timezone.utc) + timedelta(minutes=4)),
        _request("shared", "failed", level=FULL, organization_id=SECOND, reason="not_delivered"),
        _request("sold", "approved", level=FULL, organization_id=SECOND),
        _request("sold", "declined", level=VIEW, organization_id=SECOND),
        _request("alone", "pending", STRANGER),
        _grant("lab", LOCAL, "lab-approved-Ask"), _grant("shared", SECOND), _grant("lab", LOCAL, None, STRANGER),
    ])
    await db.commit()
    await take_the_role(db)
    assert await _states(db) == {
        "lab-approved-Ask": ENDED, "alone-pending-Ask": ENDED, "synced-delivering-Ask": ENDED,
        "shared-failed-Ask": ENDED,
        "sold-approved-Ask": ("approved", None),
        "sold-declined-Ask": ("declined", None),
        "alone-pending-str": ("pending", None),
    }, "what is over stays as it was, and nobody else's request is touched"
    left = (await db.execute(select(ClusterViewer.cluster_id, ClusterViewer.user_email))).all()
    assert list(map(tuple, left)) == [("lab", STRANGER)]
    assert [(row["action"], row["target_id"], row["details"].get("was")) for row in audits] == [
        ("cluster.access.remove", "lab", None), ("cluster.access.remove", "shared", None),
        ("cluster.access.decline", "alone", "pending"), ("cluster.access.decline", "shared", "failed"),
        ("cluster.access.decline", "synced", "delivering"),
    ]
    assert {row["details"]["reason"] for row in audits} == {"role_ended"}


async def test_nothing_comes_back_with_the_role_and_they_may_ask_again(hub, authentik) -> None:  # noqa: F811
    db = await world()
    asked = await requests.create(db, user(ASKER), "lab")
    request_id = asked.id
    await requests.approve(db, user(RUNNER), request_id, VIEW)
    await _removed(db)
    assert (await listing.mine(db, user(ASKER))).view_only_clusters == []
    for level in (VIEW, FULL):
        with pytest.raises(HTTPException) as caught:
            await requests.approve(db, user(RUNNER), request_id, level)
        assert caught.value.status_code == 409, "the old answer cannot be raised either"
    again = await requests.create(db, user(ASKER), "lab")
    assert again.id != request_id and again.state == "pending"


async def test_an_answer_orcahub_gives_later_is_dropped(hub, authentik) -> None:  # noqa: F811
    db = await world()
    db.add(_request("synced", "delivering", level=FULL, organization_id=SYNCED, locked_by=sweeper.WORKER_ID))
    await db.commit()
    await _removed(db)
    assert await sweeper._held(db, "synced-delivering-Ask") is None
    assert await sweeper.sweep_once(maker(db)) == 0


@pytest.mark.parametrize("role", ["partner", "admin"])
async def test_a_role_that_reaches_as_much_ends_nothing(hub, authentik, role) -> None:  # noqa: F811
    db = await world()
    db.add_all([_request("alone", "pending"), _grant("lab", LOCAL)])
    await db.commit()
    body = user_groups.AssignRoleRequest.model_construct(user_email=ASKER, role=role, organization_id=SECOND)
    await user_groups.assign_user_role(body, admin(), db)
    assert await _states(db) == {"alone-pending-Ask": ("pending", None)}
    assert len((await db.execute(select(ClusterViewer.id))).all()) == 1


async def test_a_partner_ends_only_what_its_own_organization_gave(hub, authentik) -> None:  # noqa: F811
    """A partner takes no role away, so another organization's grant is not theirs to end."""
    db = await world()
    db.add_all([
        OrganizationMember(organization_id=LOCAL, user_email=ASKER, role="tenant"),
        _request("alone", "pending"), _grant("lab", LOCAL), _grant("shared", SECOND),
    ])
    await db.commit()
    await user_groups.remove_user_from_all(ASKER, user(RUNNER), db)
    assert await _states(db) == {"alone-pending-Ask": ("pending", None)}
    assert (await db.execute(select(ClusterViewer.cluster_id))).scalars().all() == ["shared"]
