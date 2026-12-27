"""Leaving an organization also ends the View Only it gave, and every change of a member is on record.

A grant sleeps while its holder is a member. It used to wake up at the removal, so somebody who had just
been removed went on reading the whole cluster.
"""

from typing import Any, Dict, List

import pytest
from sqlalchemy import func, select

from app.core import org_scope
from app.core.request_context import RequestContext, set_request_context
from app.models.cluster_access_models import ClusterViewer
from app.models.db_models import OrganizationMember
from app.routers import integrations, user_groups
from app.services import member_removals
from app.services.organization_service import OrganizationService
from tests._cluster_access_world import ASKER, LOCAL, RUNNER, SECOND, STRANGER, SYNCED, user, world
from tests.test_a_member_push_names_its_organization import hub  # noqa: F401
from tests.test_a_removal_is_kept_until_orcahub_takes_it import authentik  # noqa: F401


@pytest.fixture(autouse=True)
def _restore():
    names = [name for name in vars(org_scope) if name.endswith("_var")]
    before = {name: getattr(org_scope, name).get() for name in names}
    yield
    for name, value in before.items():
        getattr(org_scope, name).set(value)
    set_request_context(None)


@pytest.fixture
def audits(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    monkeypatch.setattr(member_removals.activity_logger, "log_activity", lambda **kw: rows.append(kw))
    return rows


async def _reads(db: Any) -> Any:
    set_request_context(RequestContext(method="GET", path="/api/v1/instances"))
    await org_scope.org_scope_dependency(user=user(ASKER), db=db)
    return org_scope.get_current_allowed_clusters()


def _grant(cluster: str, org: int, who: str = ASKER) -> ClusterViewer:
    return ClusterViewer(cluster_id=cluster, registration_id=f"reg-{cluster}", user_email=who,
                         organization_id=org, registrant=None, granted_by=RUNNER)


async def _member(db: Any, org: int, role: str = "partner", by: str = RUNNER) -> None:
    db.add(OrganizationMember(organization_id=org, user_email=ASKER, role=role, invited_by=by))
    await db.commit()


async def _by_user_groups(db: Any) -> None:
    # The creator of LOCAL: another partner may not remove one.
    await user_groups.remove_user_from_all(ASKER, user("x@example.test"), db)


async def _by_the_organization(db: Any) -> None:
    assert await OrganizationService(db).remove_member(LOCAL, ASKER.lower(), RUNNER)


@pytest.mark.parametrize("remove", [_by_user_groups, _by_the_organization])
async def test_a_removal_ends_the_view_only_of_that_organization(hub, authentik, audits, remove) -> None:  # noqa: F811
    db = await world()
    db.add_all([_grant("lab", LOCAL), _grant("shared", SECOND), _grant("lab", LOCAL, STRANGER)])
    await _member(db, LOCAL)
    assert await _reads(db) == {"lab", "shared"}
    await remove(db)
    assert await _reads(db) == {"shared"}, "what another organization gave is not this one's to end"
    kept = (await db.execute(select(ClusterViewer.cluster_id, ClusterViewer.user_email))).all()
    assert sorted(map(tuple, kept)) == sorted([("shared", ASKER), ("lab", STRANGER)]), "nobody else loses theirs"
    assert [row["action"] for row in audits] == ["organization.member.remove"]


@pytest.mark.parametrize("how", ["named", "missing-from-the-list"])
async def test_so_does_a_removal_orcahub_sends(hub, authentik, audits, how) -> None:  # noqa: F811
    db = await world()
    db.add(_grant("synced", SYNCED))
    await _member(db, SYNCED, by=integrations.SYNC_INVITER)
    organization = integrations.SyncOrganization(id="ext-2", name="Synced Team", slug="synced-team")

    def listed(email: str, action: str = "upsert") -> Any:
        return integrations.SyncMember(email=email, role="PARTNER", organization_id="ext-2", action=action)

    if how == "named":
        assert (await integrations._upsert_synced_members(db, [listed(ASKER, "remove")], "oak_one")).removed == 1
    else:
        assert await integrations._reconcile_synced_members(
            db, [organization], [listed("synced-runner@example.test")], "oak_one", False) >= 1
    assert await db.scalar(select(func.count()).select_from(ClusterViewer)) == 0
    assert await _reads(db) == set()
    assert (ASKER in {row["details"]["member"] for row in audits if row["action"] == "organization.member.remove"})


def _facts(audits: List[Dict[str, Any]]) -> List[tuple]:
    return [(row["action"], row["target_organization_id"], row["details"]) for row in audits]


async def _assign(db: Any, role: str = "tenant", org: int = LOCAL) -> None:
    # Not validated: the request model takes no address of a reserved domain.
    body = user_groups.AssignRoleRequest.model_construct(user_email=ASKER, role=role, organization_id=org)
    await user_groups.assign_user_role(body, user("ops@example.test", "role_admin"), db)


async def test_letting_somebody_in_or_changing_their_role_is_on_record(hub, authentik, audits) -> None:  # noqa: F811
    db = await world()
    await _assign(db)
    await _assign(db)
    await _assign(db, "partner")
    assert _facts(audits) == [
        ("organization.member.add", LOCAL, {"member": ASKER, "role": "tenant"}),
        ("organization.member.role", LOCAL, {"member": ASKER, "role": "partner", "previous_role": "tenant"}),
    ], "saying the same again changes nothing"


async def test_the_organization_page_records_the_same(hub, authentik, audits) -> None:  # noqa: F811
    db = await world()
    service = OrganizationService(db)
    await service.add_member(LOCAL, ASKER, "viewer", RUNNER)
    await service.update_member_role(LOCAL, ASKER, "viewer", RUNNER)
    await service.update_member_role(LOCAL, ASKER, "member", RUNNER)
    assert _facts(audits) == [
        ("organization.member.add", LOCAL, {"member": ASKER, "role": "viewer"}),
        ("organization.member.role", LOCAL, {"member": ASKER, "role": "member", "previous_role": "viewer"}),
    ]


async def test_the_record_says_that_a_waiting_removal_was_cancelled(hub, authentik, audits) -> None:  # noqa: F811
    db = await world()
    await _member(db, SYNCED, "tenant", integrations.SYNC_INVITER)
    hub.by_key.update({"oak_one": 503, "oak_two": 503})
    await user_groups.remove_user_from_all(ASKER, user("ops@example.test", "role_admin"), db)
    await _assign(db, org=SYNCED)
    assert _facts(audits)[-1] == (
        "organization.member.add", SYNCED, {"member": ASKER, "role": "tenant", "removal_cancelled": True},
    )
