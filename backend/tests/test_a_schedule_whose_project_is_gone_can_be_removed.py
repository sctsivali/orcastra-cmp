"""A schedule nobody can run any more can still be removed, by the people it belongs to.

On a cluster two organizations hold, a deleted project loses the policy rule that recorded it, and
every authority check then answers as if the schedule did not exist: it stayed paused in the
database with nobody able to see or delete it. Removal is all this opens. Editing, resuming and
running still need live authority, and another organization still finds nothing.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select, update

from app.core import org_scope
from app.core.request_context import RequestContext, set_request_context
from app.models.db_models import (
    Organization,
    OrganizationCluster,
    OrganizationMember,
    TenantAccessPolicy,
    TenantPolicyRule,
)
from app.models.snapshot_schedule_models import SnapshotSchedule
from app.models.snapshot_schedule_schemas import SnapshotScheduleUpdateRequest
from app.routers import snapshot_schedules
from app.services import project_grants
from tests._cluster_access_world import (
    LOCAL,
    MEMBER,
    OTHER_RUNNER,
    RUNNER,
    SECOND,
    STRANGER,
    admin,
    user,
    world,
)
from tests._sqlite_session import with_json_tables

GONE, KEPT = "qa-gone", "qa-kept"
COLLEAGUE, GUEST = "colleague@example.test", "guest@example.test"
AT = datetime(2026, 12, 29, 3, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _restore():
    names = [n for n in vars(org_scope) if n.endswith("_var")]
    before = {n: getattr(org_scope, n).get() for n in names}
    yield
    for name, value in before.items():
        getattr(org_scope, name).set(value)
    set_request_context(None)


@pytest.fixture(autouse=True)
def _no_migration_lock(monkeypatch):
    @asynccontextmanager
    async def free(**_kwargs):
        yield

    monkeypatch.setattr(snapshot_schedules, "guard_instance_mutation", free)


@pytest.fixture
def audited(monkeypatch) -> list[tuple[str, dict]]:
    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        snapshot_schedules.activity_logger, "log_activity", lambda **kw: seen.append((kw["action"], kw["details"]))
    )
    return seen


def _schedule(id: int, *, cluster: str = "shared", project: str = GONE, org: Any = LOCAL, **over: Any) -> SnapshotSchedule:
    return SnapshotSchedule(**{
        "id": id, "cluster_id": cluster, "project": project, "instance_name": f"vm-{id}", "label": "nightly",
        "frequency": "daily", "hour_utc": 3, "minute_utc": 0, "keep_last": 3, "expiry_days": 7,
        "owner_email": RUNNER, "organization_id": org, "state": "paused", "next_run_at": AT, "run_state": "idle",
        "consecutive_failures": 0, "missed_runs": 0, **over,
    })


async def _world() -> Any:
    """`shared`: LOCAL and SECOND each hold it. Schedule 1 names a deleted project, 2 a live one."""
    db = with_json_tables(await world(), SnapshotSchedule)
    db.add(OrganizationMember(organization_id=LOCAL, user_email=COLLEAGUE, role="partner"))
    db.add(TenantAccessPolicy(id=1, organization_id=LOCAL, name="dashboard:shared", source="local", created_by=RUNNER))
    await db.commit()
    db.add_all([
        TenantPolicyRule(id=1, policy_id=1, cluster_id="shared", project_name=KEPT, instance_name="*", permissions=["view"]),
        _schedule(1), _schedule(2, project=KEPT, state="active"),
    ])
    await db.commit()
    return db


async def _scope(db: Any, who: Any, method: str) -> None:
    set_request_context(RequestContext(method=method, path="/api/v1/snapshot-schedules"))
    await org_scope.org_scope_dependency(user=who, db=db)


async def _list(db: Any, who: Any, **filters: Any) -> dict[int, bool]:
    await _scope(db, who, "GET")
    answer = await snapshot_schedules.list_schedules(
        **{"host": None, "project": None, "instance": None, **filters}, user=who, db=db
    )
    return {item.id: item.removal_only for item in answer.items}


async def _delete(db: Any, who: Any, schedule_id: int) -> Any:
    await _scope(db, who, "DELETE")
    return await snapshot_schedules.delete_schedule(schedule_id, None, who, db)


async def _left(db: Any) -> list[int]:
    return sorted((await db.execute(select(SnapshotSchedule.id))).scalars().all())


@pytest.mark.parametrize("who", [user(RUNNER), user(COLLEAGUE), user(MEMBER), admin()],
                         ids=["runs the organization", "another partner", "its author", "administrator"])
async def test_it_is_listed_for_removal_and_removed(who, audited) -> None:
    db = await _world()
    if who.email == MEMBER:
        (await db.get(SnapshotSchedule, 1)).owner_email = MEMBER
        await db.commit()

    assert (await _list(db, who))[1] is True
    answer = await _delete(db, who, 1)

    assert answer.success is True
    assert await _left(db) == [2]
    assert audited == [("instance.snapshot.schedule.delete",
                        {"schedule_id": 1, "schedule_label": "nightly", "removal_only": True})]


async def test_a_schedule_with_live_authority_stays_fully_manageable(audited) -> None:
    db = await _world()

    assert await _list(db, user(RUNNER)) == {1: True, 2: False}
    await _delete(db, user(RUNNER), 2)

    assert await _left(db) == [1]
    assert audited[0][1] == {"schedule_id": 2, "schedule_label": "nightly"}


@pytest.mark.parametrize("role", ["member", "tenant"])
async def test_somebody_who_only_belongs_to_the_organization_finds_nothing(role) -> None:
    """A partner who buys from this organization is a tenant of it, and does not decide for it."""
    db = await _world()
    db.add(OrganizationMember(organization_id=LOCAL, user_email=GUEST, role=role))
    await db.commit()

    assert 1 not in await _list(db, user(GUEST))
    with pytest.raises(HTTPException) as refused:
        await _delete(db, user(GUEST), 1)

    assert refused.value.status_code == 404
    assert await _left(db) == [1, 2]


@pytest.mark.parametrize("who", [OTHER_RUNNER, STRANGER])
async def test_another_organization_finds_nothing(who) -> None:
    db = await _world()

    assert await _list(db, user(who)) == {}
    with pytest.raises(HTTPException) as refused:
        await _delete(db, user(who), 1)

    assert refused.value.status_code == 404, "the same answer as an id that does not exist"
    assert await _left(db) == [1, 2]


async def test_a_former_member_finds_nothing() -> None:
    db = await _world()
    await db.execute(delete(OrganizationMember).where(OrganizationMember.user_email == RUNNER))
    await db.commit()

    assert await _list(db, user(RUNNER)) == {}
    with pytest.raises(HTTPException) as refused:
        await _delete(db, user(RUNNER), 1)
    assert refused.value.status_code == 404


async def test_an_administrator_gains_no_reach_over_a_schedule_that_still_works() -> None:
    """An Administrator outside the organization is held to the same rule as before for a live one."""
    db = await _world()

    assert await _list(db, admin()) == {1: True}
    with pytest.raises(HTTPException) as refused:
        await _delete(db, admin(), 2)
    assert refused.value.status_code == 404


@pytest.mark.parametrize("action", ["update", "pause", "resume", "run-now"])
@pytest.mark.parametrize("who", [user(RUNNER), admin()], ids=["creator", "administrator"])
async def test_only_removal_is_open(action, who) -> None:
    db = await _world()
    await _scope(db, who, "POST")
    calls = {
        "update": lambda: snapshot_schedules.update_schedule(
            SnapshotScheduleUpdateRequest(label="renamed"), 1, None, who, db, object()),
        "pause": lambda: snapshot_schedules.pause_schedule(1, None, who, db),
        "resume": lambda: snapshot_schedules.resume_schedule(1, None, who, db, object()),
        "run-now": lambda: snapshot_schedules.run_schedule_now(1, None, who, db, object()),
    }

    with pytest.raises(HTTPException) as refused:
        await calls[action]()

    assert refused.value.status_code == 404
    row = (await db.execute(select(SnapshotSchedule).where(SnapshotSchedule.id == 1))).scalar_one()
    assert (row.label, row.state) == ("nightly", "paused")


@pytest.mark.parametrize("lost", ["organization", "binding", "inactive"])
async def test_an_administrator_removes_one_whose_organization_no_longer_holds_the_cluster(lost) -> None:
    db = await _world()
    if lost == "organization":
        await db.execute(update(SnapshotSchedule).where(SnapshotSchedule.id == 2).values(organization_id=None))
    elif lost == "binding":
        await db.execute(delete(OrganizationCluster).where(
            OrganizationCluster.cluster_id == "shared", OrganizationCluster.organization_id == LOCAL))
    else:
        await db.execute(update(Organization).where(Organization.id == LOCAL).values(is_active=False))
    await db.commit()

    assert (await _list(db, admin()))[2] is True
    with pytest.raises(HTTPException) as refused:
        await _delete(db, user(OTHER_RUNNER), 2)
    assert refused.value.status_code == 404, "the other holder of the cluster still finds nothing"
    await _delete(db, admin(), 2)
    assert await _left(db) == [1]


async def test_a_cluster_filter_keeps_other_clusters_out() -> None:
    db = await _world()
    db.add(_schedule(3, cluster="lab", project="default", state="active"))
    await db.commit()

    assert await _list(db, user(RUNNER), host="shared") == {1: True, 2: False}
    assert await _list(db, user(RUNNER), host="lab") == {3: False}


async def test_deleting_a_project_ends_every_schedule_that_named_it(monkeypatch) -> None:
    db = await _world()
    db.add_all([
        _schedule(3, project=KEPT, org=SECOND, owner_email=OTHER_RUNNER),
        _schedule(4, cluster="lab", project=KEPT),
    ])
    await db.commit()
    seen: list[dict] = []
    monkeypatch.setattr(project_grants.activity_logger, "log_activity", lambda **kw: seen.append(kw))

    note = await project_grants.forget_deleted_project(db, cluster_id="shared", project_name=KEPT)

    assert note == ""
    assert await _left(db) == [1, 4], "the same project name on another cluster is another project"
    assert seen[-1]["result"] == "success"
    assert seen[-1]["details"]["schedules_removed"] == 2
    assert seen[-1]["details"]["rules_removed"] == 1


async def test_renaming_a_project_leaves_the_schedules_of_the_old_name(monkeypatch) -> None:
    """The rename path holds no cluster lock, so a project made meanwhile may own them already."""
    from app.core import database
    from app.services import stranded_rules

    db = await _world()
    monkeypatch.setattr(project_grants.activity_logger, "log_activity", lambda **_kw: None)

    @asynccontextmanager
    async def session():
        yield db

    monkeypatch.setattr(database, "async_session_maker", session)
    target = stranded_rules.raw_stranding_target("POST", f"/1.0/projects/{KEPT}", {"name": "qa-new"}, "default")
    forget = await stranded_rules.capture("shared", target)
    assert forget is not None
    await forget("Success")

    assert await _left(db) == [1, 2]
    assert (await db.execute(select(TenantPolicyRule.id))).scalars().all() == []
