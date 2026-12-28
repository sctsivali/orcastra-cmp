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
from app.models.db_models import (
    Organization,
    OrganizationCluster,
    OrganizationOwnerKey,
    TenantAccessPolicy,
    TenantPolicyRule,
)
from app.models.task_journal_models import ClusterLog
from app.routers import tasks
from app.services.task_journal import present
from tests._cluster_access_world import ASKER, LOCAL, LONER, OTHER_RUNNER, RUNNER, SECOND, STRANGER, SYNCED, user, world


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


async def test_a_viewer_gets_nobodys_private_key(monkeypatch) -> None:
    """A key record from before owners were stamped is readable by the people who hold its cluster, and
    it opens a private key that can change the cluster. A viewer does not hold it."""
    from app.routers import my_keys, my_keys_activity

    records = {
        "old": {"id": "old", "node": "lab"},
        "mine": {"id": "mine", "node": "lab", "owner_email": ASKER},
        "elsewhere": {"id": "elsewhere", "node": "own"},
    }

    class _Vault:
        def vault_read(self, path, use_cache):
            return records[path.split("/")[-2]]

    db = await _world()
    db.add(OrganizationCluster(organization_id=None, cluster_id="own", registered_by=ASKER))
    await db.commit()
    await _scope(db, user(ASKER), path="/api/v1/my-keys")
    for key_id in ("old", "mine"):
        assert not my_keys._owned_by_caller(records[key_id], ASKER)
        with pytest.raises(HTTPException) as refused:
            my_keys._authorize_key(_Vault(), key_id, ASKER)
        assert (refused.value.status_code, refused.value.detail) == (404, "Key not found")
    assert my_keys._authorize_key(_Vault(), "elsewhere", ASKER) == records["elsewhere"]
    assert "lab" in my_keys_activity._scope(user(ASKER)).shared_clusters

    await _scope(db, user(RUNNER), path="/api/v1/my-keys")
    assert my_keys._authorize_key(_Vault(), "old", RUNNER) == records["old"]


async def test_no_configuration_a_viewer_reads_can_carry_a_secret() -> None:
    from types import SimpleNamespace

    from app.core import host_detail
    from app.routers.network_acls import NetworkACLInfo
    from app.routers.networks import NetworkInfo
    from app.routers.storage_pools import StoragePoolInfo, StoragePoolListResponse
    from app.routers.storage_volumes import StorageVolumeInfo

    await _scope(await _world(), user(ASKER))

    def network(node):
        return NetworkInfo(name="n", node=node, type="bridge", description="uplink", config={
            "ipv4.address": "10.0.0.1/24", "bgp.peers.a.password": "x", "tunnel.a.remote": "x", "user.note": "x"})

    def pool(node):
        return StoragePoolInfo(name="p", node=node, driver="powerflex", description="fast",
                               config={"powerflex.user.password": "x", "size": "10GiB"})

    def volume(node):
        return StorageVolumeInfo(name="v", node=node, type="custom", pool="p", location="node-1",
                                 config={"size": "10GiB", "user.token": "x"})

    def acl(node):
        return NetworkACLInfo(name="a", node=node, description="d", config={"user.token": "x"})

    seen = host_detail.network_for_tier(network("lab"), "partner")
    assert seen.config == {"ipv4.address": "10.0.0.1/24"} and seen.description == "uplink"
    seen = host_detail.pool_for_tier(pool("lab"), "partner")
    assert seen.config == {} and (seen.driver, seen.description) == ("powerflex", "fast")
    seen = host_detail.volume_for_tier(volume("lab"), "partner")
    assert seen.config == {"size": "10GiB"} and seen.location == "node-1"
    seen = host_detail.acl_for_tier(acl("lab"), "partner")
    assert seen.config == {} and seen.description == "d"
    project = SimpleNamespace(config={"limits.cpu": "2", "features.images": "true", "user.token": "x"})
    project.model_copy = lambda update: SimpleNamespace(**{**vars(project), **update})
    assert host_detail.project_for_tier(project, "lab", "partner").config == {"limits.cpu": "2", "features.images": "true"}
    assert "user.token" in host_detail.project_for_tier(project, "own", "partner").config

    listed = StoragePoolListResponse(pools=[pool("lab"), pool("own")], total=2, nodes=["lab", "own"])
    assert [bool(p.config) for p in host_detail.pool_list_for_tier(listed, "partner").pools] == [False, True]
    for cut, whole in ((host_detail.network_for_tier, network), (host_detail.pool_for_tier, pool),
                       (host_detail.volume_for_tier, volume), (host_detail.acl_for_tier, acl)):
        assert cut(whole("own"), "partner") == whole("own"), "a cluster the caller runs is untouched"


def test_every_list_of_configured_objects_is_cut_for_a_viewer() -> None:
    """The lists skip the per-row cut for a Partner to save work; a viewer is the exception."""
    import inspect

    from app.routers import network_acls, networks

    for handler in (networks.list_networks, network_acls.list_network_acls):
        assert "needs_row_cut(tier)" in inspect.getsource(handler)


async def test_a_project_and_a_device_lose_their_free_form_keys_for_a_viewer() -> None:
    from types import SimpleNamespace

    from app.core import host_detail
    from app.routers import projects

    await _scope(await _world(), user(ASKER))

    class _Row(SimpleNamespace):
        def model_copy(self, update):
            return _Row(**{**vars(self), **update})

    def answer(host):
        row = _Row(name="default", config={"limits.cpu": "2", "user.token": "x"}, used_by=[])
        return projects._for_caller(_Row(host=host, projects=[row])).projects[0].config

    assert answer("lab") == {"limits.cpu": "2"}
    assert answer("own") == {"limits.cpu": "2", "user.token": "x"}

    devices = {"eth0": {"type": "nic", "parent": "br0", "user.token": "x"}}
    clean = {"eth0": {"type": "nic", "parent": "br0"}}
    for where, expected in (("lab", clean), ("own", devices)):
        vm = _Row(host=where, config={}, devices=devices, expanded_devices=devices)
        seen = host_detail.vm_for_tier(vm, "partner")
        assert (seen.devices, seen.expanded_devices) == (expected, expected)
        assert host_detail.profile_for_tier(_Row(node=where, config={}, devices=devices), "partner").devices == expected
    without_config = host_detail.vm_for_tier(_Row(host="lab", config=None, devices=devices, expanded_devices=None), "partner")
    assert without_config.devices == clean and without_config.expanded_devices is None


async def test_who_opened_a_session_or_broke_the_glass_is_not_a_viewers_to_read(monkeypatch) -> None:
    """Those lists name staff and customers. They are kept for the people answerable for the cluster."""
    from sqlalchemy.dialects import sqlite

    from app.routers import break_glass, console

    db = await _world()
    db.add(OrganizationCluster(organization_id=None, cluster_id="own", registered_by=ASKER))
    await db.commit()
    await _scope(db, user(ASKER), path="/api/v1/console/sessions/audit")
    asked = {}

    class _Tracker:
        async def list_active(self, **kwargs):
            asked["live"] = kwargs["allowed_clusters"]
            return [], False

    async def _grants(_db, **kwargs):
        asked["grants"] = kwargs["cluster_filter"]
        return []

    monkeypatch.setattr(console, "get_session_tracker", _Tracker)
    monkeypatch.setattr(break_glass.break_glass_service, "list_grants", _grants)
    await console.list_active_tracked_sessions(None, instance_name=None, host=None, scope="org", _rbac=user(ASKER))
    await break_glass.list_grants(mine=False, user=user(ASKER), db=db)
    assert asked == {"live": {"own"}, "grants": {"own"}}
    written = " ".join(
        str(c.compile(dialect=sqlite.dialect(), compile_kwargs={"literal_binds": True}))
        for c in console._session_audit_org_conditions()
    )
    assert "'own'" in written and "'lab'" not in written


@pytest.mark.parametrize("kind", ["vms", "volumes", "profiles"])
async def test_a_list_cuts_the_config_of_the_viewed_cluster_only(kind) -> None:
    """A list goes through its own function, so the cut of one row says nothing about a page of them."""
    from app.core import host_detail
    from app.models.schemas import VMInfo, VMListResponse
    from app.routers.profiles import ProfileInfo, ProfileListResponse
    from app.routers.storage_volumes import StorageVolumeInfo, StorageVolumeListResponse

    row, listing, cut, place = {
        "vms": (VMInfo, VMListResponse, host_detail.vm_list_for_tier, "host"),
        "volumes": (StorageVolumeInfo, StorageVolumeListResponse, host_detail.volume_list_for_tier, "node"),
        "profiles": (ProfileInfo, ProfileListResponse, host_detail.profile_list_for_tier, "node"),
    }[kind]
    await _scope(await _world(), user(ASKER))
    secret = {"user.token": "hunter2", "cloud-init.user-data": "password: hunter2"}
    rows = [row.model_construct(name="one", config=dict(secret), devices={"eth0": {"user.note": "hunter2"}},
                                expanded_devices=None, **{place: cluster}) for cluster in ("lab", "mine")]
    page = listing.model_construct(total=2, **{kind: rows})
    viewed, own = getattr(cut(page, "partner"), kind)
    assert "hunter2" not in repr(viewed.model_dump(warnings=False))
    assert own.config == secret


async def test_a_viewer_let_in_by_the_seller_sees_its_sales_and_nobody_elses() -> None:
    """On a shared cluster a sale belongs to the side of the key that made it."""
    db = await _world("shared")
    db.add_all([
        Organization(id=20, name="Ours sold", slug="ours-sold", source="orcahub", external_id="b-1",
                     api_key_id="oak_ours", created_by=RUNNER),
        Organization(id=21, name="Theirs sold", slug="theirs-sold", source="orcahub", external_id="b-2",
                     api_key_id="oak_theirs", created_by="other-minter@example.test"),
    ])
    await db.commit()
    db.add_all([
        OrganizationCluster(organization_id=20, cluster_id="shared"),
        OrganizationCluster(organization_id=21, cluster_id="shared"),
        TenantAccessPolicy(id=30, organization_id=20, name="ours-sold", created_by="system"),
        TenantAccessPolicy(id=31, organization_id=21, name="theirs-sold", created_by="system"),
        TenantPolicyRule(policy_id=30, cluster_id="shared", project_name="our-customer", permissions=["view"]),
        TenantPolicyRule(policy_id=31, cluster_id="shared", project_name="their-customer", permissions=["view"]),
    ])
    await db.commit()
    await _scope(db, user(ASKER))
    assert org_scope.visible_projects_for("shared") == {"default", "our-customer"}


async def test_a_viewer_let_in_by_a_synced_seller_sees_the_sales_of_its_own_key() -> None:
    """The seller's organization came from OrcaHub, so nobody's name is on it: its key says whose sales they are."""
    db = await _world("synced", org=SYNCED)
    db.add_all([
        Organization(id=20, name="Sold by them", slug="sold-by-them", source="orcahub", external_id="b-1",
                     api_key_id="oak_one", created_by="somebody@example.test"),
        # Its first organization is this one, so another seller's sales are no part of the side.
        Organization(id=22, name="Other seller", slug="other-seller", source="orcahub", external_id="s-2",
                     api_key_id="oak_other", created_by="system"),
        Organization(id=23, name="Sold by the other", slug="sold-by-the-other", source="orcahub", external_id="b-2",
                     api_key_id="oak_other", created_by="somebody@example.test"),
    ])
    await db.commit()
    db.add_all([
        OrganizationCluster(organization_id=22, cluster_id="synced", registered_by="seller-two@example.test"),
        OrganizationCluster(organization_id=20, cluster_id="synced"),
        OrganizationCluster(organization_id=23, cluster_id="synced"),
        TenantAccessPolicy(id=30, organization_id=20, name="ours-sold", created_by="system"),
        TenantAccessPolicy(id=31, organization_id=23, name="theirs-sold", created_by="system"),
        TenantPolicyRule(policy_id=30, cluster_id="synced", project_name="our-customer", permissions=["view"]),
        TenantPolicyRule(policy_id=31, cluster_id="synced", project_name="their-customer", permissions=["view"]),
    ])
    await db.commit()
    await _scope(db, user(ASKER))
    assert org_scope.visible_projects_for("synced") == {"default", "our-customer"}


async def _sold(db, cluster, key, project, org_id=20):
    """A customer's project on the cluster, sold through this key."""
    db.add(Organization(id=org_id, name=project, slug=project, source="orcahub", external_id=project,
                        api_key_id=key, created_by="somebody@example.test"))
    await db.commit()
    db.add_all([
        OrganizationCluster(organization_id=org_id, cluster_id=cluster),
        TenantAccessPolicy(id=org_id, organization_id=org_id, name=project, created_by="system"),
        TenantPolicyRule(policy_id=org_id, cluster_id=cluster, project_name=project, permissions=["view"]),
    ])
    await db.commit()


async def test_a_key_that_was_only_lent_to_the_seller_brings_no_sales_along() -> None:
    """An enrolled or Administrator-added key may write for an organization; what it sold is another side's."""
    db = await _world("synced", org=SYNCED)
    db.add(OrganizationCluster(organization_id=SECOND, cluster_id="synced", registered_by=OTHER_RUNNER))
    await _sold(db, "synced", "oak_one", "our-customer", 20)
    await _sold(db, "synced", "oak_two", "their-customer", 21)
    await _scope(db, user(ASKER))
    assert org_scope.visible_projects_for("synced") == {"default", "our-customer"}


async def test_a_key_that_was_only_lent_to_the_registrants_organization_brings_no_sales_along() -> None:
    db = await _world("shared")
    db.add(Organization(id=19, name="Made by them", slug="made-by-them", source="local", created_by=RUNNER))
    await db.commit()
    db.add(OrganizationOwnerKey(organization_id=19, api_key_id="oak_theirs", added_via="enroll"))
    await _sold(db, "shared", "oak_theirs", "their-customer")
    await _scope(db, user(ASKER))
    assert org_scope.visible_projects_for("shared") == {"default"}


@pytest.mark.parametrize("earlier", [
    {"created_by": "system", "is_active": False}, {"created_by": "minter@example.test"},
])
async def test_the_seller_is_the_first_live_organization_its_own_sync_made(earlier) -> None:
    """Neither a closed organization nor a customer from before takes the seller's sales away from it."""
    db = await _world("synced", org=SYNCED)
    db.add_all([
        Organization(id=0, name="Earlier", slug="earlier", source="orcahub", external_id="e-0",
                     api_key_id="oak_one", **earlier),
        OrganizationCluster(organization_id=SECOND, cluster_id="synced", registered_by=OTHER_RUNNER),
    ])
    await db.commit()
    await _sold(db, "synced", "oak_one", "our-customer")
    await _scope(db, user(ASKER))
    assert org_scope.visible_projects_for("synced") == {"default", "our-customer"}


@pytest.mark.parametrize("given_by, held_by", [(LOCAL, None), (None, LOCAL)])
async def test_a_grant_ends_when_the_cluster_moves_between_a_person_and_an_organization(given_by, held_by) -> None:
    db = await _world(org=given_by, registrant=RUNNER)
    binding = (await db.execute(select(OrganizationCluster).where(OrganizationCluster.cluster_id == "lab"))).scalar_one()
    binding.organization_id = given_by
    await db.commit()
    await _scope(db, user(ASKER))
    assert org_scope.get_current_allowed_clusters() == {"lab"}
    binding.organization_id = held_by
    await db.commit()
    await _scope(db, user(ASKER))
    assert org_scope.get_current_allowed_clusters() == set()


# ── who did what there ─────────────────────────────────────────────────────────────────────────


def _log(cluster, actor="customer@buyer.example", kind="user", **fields):
    return {"id": 1, "ts": datetime.now(timezone.utc), "kind": "audit", "severity": "info", "cluster_id": cluster,
            "project": "customer-1", "resource_type": "instance", "resource_name": "vm",
            "action": "integration.instance.console_open", "message": "Opened", "actor_email": actor,
            "actor_role": "partner", "actor_kind": kind, "api_key_id": "oak_1", "result": "success",
            "request_id": "r-1", "target_organization_id": 1,
            "details": {"claimed_user_email": "customer@buyer.example", "image": "ubuntu"}, **fields}


@pytest.mark.parametrize("kind,label", [("user", "Another user"), ("external", "Another user"),
                                        ("api_key", "An integration"), ("system", None)])
async def test_the_activity_of_a_viewed_cluster_names_nobody(kind, label) -> None:
    db = await _world()
    await _scope(db, user(ASKER))
    row = present.log_row(_log("lab", kind=kind), tier="partner", caller_email=ASKER)
    assert (row["actor_email"], row["api_key_id"], row["actor_label"]) == (None, None, label)
    assert row["details"] == {"image": "ubuntu"} and "buyer.example" not in str(row)
    assert row["message"] and row["resource_name"] == "vm", "what happened stays readable"


async def test_a_task_there_names_nobody_either() -> None:
    db = await _world()
    await _scope(db, user(ASKER))
    moment = datetime.now(timezone.utc)
    task = {**_log("lab"), "seq": 1, "status": "success", "created_at": moment, "updated_at": moment,
            "metadata": {"requestor": {"username": "staff@example.test", "protocol": "oidc"}, "note": "x", "image": "a"}}
    row = present.task_row(task, tier="partner", caller_email=ASKER)
    assert (row["actor_email"], row["requestor"], row["metadata"]) == (None, None, {"image": "a"})
    own = present.task_row({**task, "actor_email": ASKER}, tier="partner", caller_email=ASKER)
    assert own["actor_email"] == ASKER


async def test_a_cluster_they_hold_keeps_its_names() -> None:
    db = await _world()
    await _scope(db, user(RUNNER))
    row = present.log_row(_log("lab"), tier="partner", caller_email=RUNNER)
    assert row["actor_email"] == "customer@buyer.example" and row["details"]["claimed_user_email"]


async def test_the_actor_filter_does_not_confirm_a_name_there() -> None:
    db = await _world()
    await _scope(db, user(ASKER))

    def where(actor):
        return " AND ".join(str(term.compile(compile_kwargs={"literal_binds": True}))
                            for term in tasks.by_actor(ClusterLog, actor, user(ASKER)))

    assert "NOT IN ('lab')" in where("customer@buyer.example")
    assert "NOT IN" not in where("me") and "NOT IN" not in where(ASKER) and where(None) == ""
    await _scope(db, user(RUNNER))
    assert "NOT IN" not in where("customer@buyer.example")
