"""Who made, renamed or deleted an organization, and who gave it or took from it a cluster, is recorded.

A binding decides who reaches a cluster and whose keys are narrowed there, and none of these left a
line in the activity log. The row names no cluster as its host: that would show another party on the
cluster who else holds it.
"""

from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException

from app.routers import organizations as routes
from app.services.activity_catalogue import ACTION_CATEGORIES, HIGH_SEVERITY_ACTIONS, EventCategory
from app.services.task_journal.action_wording import AUDIT_ACTION_WORDING
from tests._cluster_access_world import LOCAL, RUNNER, SECOND, admin, user, world
from tests.test_a_removed_person_loses_the_keys_they_made import audits  # noqa: F401

ACTIONS = ["organization.create", "organization.update", "organization.delete",
           "organization.cluster.bind", "organization.cluster.unbind"]


@pytest.fixture(autouse=True)
def _alone(monkeypatch):
    """The locks and the share audit have their own tests, and their tables are not in this world."""
    @asynccontextmanager
    async def _open(*_a, **_k):
        yield

    async def safe(*_a, **_k):
        return None

    async def no_history(*_a, **_k):
        return 0, 0

    monkeypatch.setattr(routes.OrganizationService, "migration_history", no_history)
    monkeypatch.setattr(routes, "_guard_organization_write", _open)
    monkeypatch.setattr(routes, "_guard_cluster_write", _open)
    monkeypatch.setattr("app.services.organization_service.assert_cluster_safe_to_share", safe)


def _rows(audits):  # noqa: F811
    return [row for row in audits if row["action"].startswith("organization.") and ".member." not in row["action"]]


async def test_an_organization_that_is_made_renamed_and_deleted(audits):  # noqa: F811
    db = await world()
    made = await routes.create_organization(
        routes.OrgCreateRequest(name="Field Team", description=None), user(RUNNER), db)
    await routes.update_organization(made.id, routes.OrgUpdateRequest(name="Field Crew"), user(RUNNER), db)
    await routes.delete_organization(made.id, admin(), db)
    create, update, delete = _rows(audits)

    assert create["action"] == "organization.create"
    assert create["target_id"] == str(made.id) and create["target_organization_id"] == made.id
    assert create["details"]["name"] == "Field Team"
    assert update["before_state"] == {"name": "Field Team"} and update["after_state"] == {"name": "Field Crew"}
    assert delete["details"] == {"name": "Field Crew", "slug": made.slug, "source": "local", "members": 1, "clusters": []}
    assert delete.get("target_organization_id") is None, "a foreign key to a row that is gone would lose the record"


async def test_a_deletion_names_the_clusters_it_took_from_the_organization(audits):  # noqa: F811
    db = await world()
    await routes.delete_organization(LOCAL, admin(), db)
    [row] = _rows(audits)

    assert row["details"]["clusters"] == ["lab", "shared"] and row["details"]["members"] == 3


async def test_a_save_that_changes_nothing_records_nothing(audits):  # noqa: F811
    db = await world()
    await routes.update_organization(LOCAL, routes.OrgUpdateRequest(name="Lab Team"), user(RUNNER), db)

    assert _rows(audits) == []


async def test_a_cluster_given_to_an_organization_and_taken_out_again(audits):  # noqa: F811
    db = await world()
    await routes.bind_cluster(SECOND, routes.ClusterBindRequest(cluster_id="lab"), admin(), db)
    await routes.unbind_cluster(SECOND, "lab", admin(), db)
    bind, unbind = _rows(audits)

    for row, action in ((bind, "organization.cluster.bind"), (unbind, "organization.cluster.unbind")):
        assert row["action"] == action
        assert row["target_id"] == str(SECOND) and row["target_organization_id"] == SECOND
        assert row.get("target_host") is None
        assert row["details"]["cluster_id"] == "lab" and row["details"]["binding_kind"] == "granted"


async def test_a_refused_change_is_not_recorded_as_one(audits):  # noqa: F811
    db = await world()
    for refused in (
        routes.bind_cluster(LOCAL, routes.ClusterBindRequest(cluster_id="lab"), admin(), db),
        routes.unbind_cluster(LOCAL, "synced", admin(), db),
        routes.unbind_cluster(LOCAL, "lab", user("stranger@example.test"), db),
        routes.delete_organization(404, admin(), db),
    ):
        with pytest.raises(HTTPException):
            await refused

    assert _rows(audits) == []
    assert [b.cluster_id for b in await routes.OrganizationService(db).list_clusters(LOCAL)] == ["lab", "shared"]


@pytest.mark.parametrize("action", ACTIONS)
def test_every_action_is_named_and_filed(action):
    assert ACTION_CATEGORIES[action] == EventCategory.ADMIN
    assert AUDIT_ACTION_WORDING[action]


def test_the_ones_that_change_who_reaches_a_cluster_are_alertable():
    assert {"organization.delete", "organization.cluster.bind", "organization.cluster.unbind"} <= HIGH_SEVERITY_ACTIONS
