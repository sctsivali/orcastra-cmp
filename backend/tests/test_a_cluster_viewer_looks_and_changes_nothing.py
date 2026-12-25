"""A view-only grant opens one cluster for reading and nothing else.

The grant is read by the request scope alone, and only on a request that reads. A change is judged as
if the grant did not exist, so no write path, key, binding or registration has to know about it.
"""

from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select

from app.core import org_scope
from app.core.request_context import RequestContext, set_request_context
from app.models.cluster_access_models import ClusterViewer
from app.models.cluster_registration_models import ClusterRegistration
from app.models.db_models import Organization, OrganizationCluster, TenantAccessPolicy, TenantPolicyRule
from tests._cluster_access_world import ASKER, LOCAL, LONER, RUNNER, SECOND, STRANGER, user, world


@pytest.fixture(autouse=True)
def _restore():
    names = [n for n in vars(org_scope) if n.endswith("_var")]
    before = {n: getattr(org_scope, n).get() for n in names}
    yield
    for name, value in before.items():
        getattr(org_scope, name).set(value)
    set_request_context(None)


async def _world(cluster="lab", org=LOCAL, registrant=None):
    db = await world()
    db.add(ClusterViewer(cluster_id=cluster, registration_id=f"reg-{cluster}", user_email=ASKER,
                         organization_id=org, registrant=registrant, granted_by=RUNNER))
    await db.commit()
    return db


async def _scope(db, who, method="GET", path="/api/v1/instances"):
    set_request_context(RequestContext(method=method, path=path))
    await org_scope.org_scope_dependency(user=who, db=db)


async def test_a_viewer_reads_the_whole_cluster(monkeypatch) -> None:
    db = await _world()
    await _scope(db, user(ASKER.lower()))
    org_scope.verify_cluster_access("lab")
    assert org_scope.get_current_allowed_clusters() == {"lab"}
    assert org_scope.verify_project_access("lab", "customer-1") == "customer-1"
    assert org_scope.check_tenant_permission("lab", "customer-1", "vm", "view")
    assert org_scope.current_view_only_clusters() == frozenset({"lab"})


@pytest.mark.parametrize("permission", ["operate", "console", "snapshot", "file_transfer", "rebuild"])
async def test_a_read_that_needs_more_than_viewing_is_refused(permission) -> None:
    await _scope(await _world(), user(ASKER))
    assert not org_scope.check_tenant_permission("lab", "default", "vm", permission)


@pytest.mark.parametrize("method, path", [
    ("POST", "/api/v1/instances/vm/start"), ("DELETE", "/api/v1/instances/vm"),
    ("PUT", "/api/v1/nodes/lab"), ("PATCH", "/api/v1/instances/vm"),
])
async def test_a_change_is_judged_without_the_grant(method, path) -> None:
    await _scope(await _world(), user(ASKER), method, path)
    assert org_scope.get_current_allowed_clusters() == set(), "no write path sees the cluster at all"
    with pytest.raises(HTTPException) as refused:
        org_scope.verify_cluster_access("lab")
    assert refused.value.status_code == 403
    assert "View Only" in refused.value.detail and "Full Access" in refused.value.detail


async def test_a_socket_ticket_is_a_read() -> None:
    await _scope(await _world(), user(ASKER), "POST", "/api/v1/ws-tickets")
    org_scope.verify_cluster_access("lab")


async def test_a_console_socket_is_a_change_and_a_feed_is_a_read(monkeypatch) -> None:
    from app.core import database
    from tests._cluster_access_world import maker

    db = await _world()
    monkeypatch.setattr(database, "async_session_maker", maker(db))
    set_request_context(None)
    await org_scope.set_org_scope_for_ws(user(ASKER))
    org_scope.verify_cluster_access("lab")
    await org_scope.set_org_scope_for_ws(user(ASKER), interactive=True)
    with pytest.raises(HTTPException):
        org_scope.verify_cluster_access("lab")


async def test_nobody_else_gains_anything() -> None:
    db = await _world()
    await _scope(db, user(STRANGER))
    assert org_scope.get_current_allowed_clusters() == set()
    await _scope(db, user(ASKER, "role_tenant"))
    assert org_scope.get_current_allowed_clusters() == set(), "a Tenant's reach is its policies"


async def _drop_binding(db):
    await db.execute(delete(OrganizationCluster).where(OrganizationCluster.cluster_id == "lab"))


async def _new_registration(db):
    row = (await db.execute(select(ClusterRegistration).where(ClusterRegistration.cluster_id == "lab"))).scalar_one()
    row.ended_at = datetime.now(timezone.utc)
    db.add(ClusterRegistration(cluster_id="lab", registration_id="reg-lab-2"))


async def _inactive(db):
    (await db.get(Organization, LOCAL)).is_active = False


async def _only_a_sale_left(db):
    row = (await db.execute(select(OrganizationCluster).where(OrganizationCluster.cluster_id == "lab"))).scalar_one()
    row.registered_by = None


@pytest.mark.parametrize("change", [_drop_binding, _new_registration, _inactive, _only_a_sale_left])
async def test_the_grant_ends_with_what_it_was_given_on(change) -> None:
    db = await _world()
    await change(db)
    await db.commit()
    await _scope(db, user(ASKER))
    assert org_scope.get_current_allowed_clusters() == set()


async def test_a_cluster_without_an_organization_follows_its_registrant() -> None:
    db = await _world("alone", None, LONER)
    await _scope(db, user(ASKER))
    assert org_scope.get_current_allowed_clusters() == {"alone"}
    row = (await db.execute(select(OrganizationCluster).where(OrganizationCluster.cluster_id == "alone"))).scalar_one()
    row.registered_by = STRANGER
    await db.commit()
    await _scope(db, user(ASKER))
    assert org_scope.get_current_allowed_clusters() == set()


async def test_on_a_shared_cluster_a_viewer_sees_no_more_than_the_organization_that_let_them_in() -> None:
    db = await _world("shared")
    db.add_all([
        TenantAccessPolicy(id=10, organization_id=LOCAL, name="ours", created_by=RUNNER),
        TenantAccessPolicy(id=11, organization_id=SECOND, name="theirs", created_by="y@example.test"),
        TenantPolicyRule(policy_id=10, cluster_id="shared", project_name="ours", permissions=["view"]),
        TenantPolicyRule(policy_id=11, cluster_id="shared", project_name="theirs", permissions=["view"]),
    ])
    await db.commit()
    await _scope(db, user(ASKER))
    assert org_scope.visible_projects_for("shared") == {"default", "ours"}
    with pytest.raises(HTTPException):
        org_scope.verify_project_access("shared", "theirs")


async def test_someone_who_reaches_the_cluster_themselves_keeps_their_own_rules() -> None:
    db = await _world()
    db.add(OrganizationCluster(organization_id=None, cluster_id="lab", registered_by=ASKER))
    await db.commit()
    await _scope(db, user(ASKER), "POST", "/api/v1/instances")
    org_scope.verify_cluster_access("lab")
    assert org_scope.current_view_only_clusters() == frozenset()


async def test_a_viewer_and_an_owner_never_share_a_cached_answer() -> None:
    db = await _world()
    await _scope(db, user(RUNNER))
    org_scope.set_allowed_clusters({"lab"})
    owner = org_scope.get_scope_cache_key("instances")
    await _scope(db, user(ASKER))
    assert org_scope.get_scope_cache_key("instances") != owner


async def test_the_grant_is_not_ownership_anywhere_else() -> None:
    db = await _world()
    assert await org_scope.get_user_allowed_clusters(user(ASKER), db) == set()
    assert await org_scope.get_owned_clusters_ignoring_admin(user(ASKER), db) == set()
    assert await org_scope.get_user_org_ids(user(ASKER), db) == []


async def test_an_instance_shows_a_viewer_no_cloud_init_or_environment() -> None:
    from app.core.host_detail import profile_for_tier, vm_for_tier
    from app.routers.profiles import ProfileInfo

    await _scope(await _world(), user(ASKER))
    config = {"limits.cpu": "2", "cloud-init.user-data": "password: x", "environment.TOKEN": "x", "user.note": "x"}

    class _Vm:
        def __init__(self, **kw): self.__dict__.update(kw)
        def model_copy(self, update): return _Vm(**{**self.__dict__, **update})

    vm = vm_for_tier(_Vm(host="lab", config=config, location="node-1"), "partner")
    assert vm.config == {"limits.cpu": "2"} and vm.location == "node-1"
    assert vm_for_tier(_Vm(host="mine", config=config), "partner").config == config
    profile = ProfileInfo(name="p", node="lab", config=config, description="d")
    assert profile_for_tier(profile, "partner").config == {"limits.cpu": "2"}
    assert profile_for_tier(profile, "partner").description == "d"
