"""An Administrator ends a purchase OrcaHub never ended.

The revoke never came (the owner key is gone), so the buyer kept its access and everybody else on
the cluster stayed limited. Ending it removes what the purchase gives on that one cluster, says so
in the activity log with the reason, and leaves the binding, other clusters and local rules alone.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, List

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.core.auth import AuthenticatedUser, get_current_user
from app.core.database import get_db
from app.models.db_models import (
    Organization,
    OrganizationCluster,
    OrganizationMember,
    TenantAccessPolicy,
    TenantPolicyAssignment,
    TenantPolicyRule,
)
from app.routers import organizations as routes
from app.services import cluster_parties
from tests.test_an_ended_sale_stops_holding_the_cluster import (
    CLUSTER,
    FOUNDER,
    HOME,
    OVER,
    OWNER,
    RETENTION,
    RIVAL,
    RUNNING,
    SOLD,
    _buy,
    _held,
    _world,
)

TENANT = "tenant@example.test"
PATH = f"/organizations/{SOLD}/clusters/{CLUSTER}/end-purchase"
WHY = {"reason": "The owner key was deleted; OrcaHub cannot send the revoke."}


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch) -> None:
    @asynccontextmanager
    async def _open(*_a: Any, **_k: Any):
        yield

    monkeypatch.setattr(routes, "guard_cluster_mutation", _open)


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> dict:
    out: dict = {"rows": [], "bounds": []}
    monkeypatch.setattr(routes.activity_logger, "log_activity", lambda **row: out["rows"].append(row))
    monkeypatch.setattr(routes, "forget_cluster_bounds", out["bounds"].append)
    return out


async def _call(db: Any, method: str = "POST", group: str = "role_admin", path: str = PATH, json: Any = WHY) -> httpx.Response:
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        user_id="sub-ops", email="ops@example.test", groups=[group] if group else [])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, json=json if method == "POST" else None)


async def _assign(db: Any, email: str) -> None:
    policy = (await db.execute(select(TenantAccessPolicy).where(TenantAccessPolicy.organization_id == SOLD))).scalars().first()
    member = OrganizationMember(organization_id=SOLD, user_email=email, role="tenant")
    db.add(member)
    await db.commit()
    db.add(TenantPolicyAssignment(policy_id=policy.id, org_member_id=member.id, assigned_by="orcahub-provisioning", source="orcahub"))
    await db.commit()


async def _left(db: Any, model: Any) -> List[Any]:
    return list((await db.execute(select(model))).scalars().all())


async def test_the_preview_says_who_loses_access_and_who_is_no_longer_limited(told) -> None:
    db = await _world(RUNNING)
    await _assign(db, TENANT)
    answer = (await _call(db, "GET")).json()
    assert answer["phase"] == "active" and answer["projects"] == ["shop-2"] and answer["people"] == [TENANT]
    assert answer["organizations_freed"] == [f"org-{HOME}"]
    assert len(await _left(db, TenantPolicyRule)) == 1 and await _held(db), "reading it changed nothing"
    assert told == {"rows": [], "bounds": []}


async def test_the_preview_does_not_name_an_organization_that_is_not_on_the_cluster(told) -> None:
    db = await _world(RUNNING)
    db.add_all([Organization(id=RIVAL, name="elsewhere", slug="elsewhere", created_by="system", source="orcahub"),
                OrganizationMember(organization_id=RIVAL, user_email=OWNER, role="partner")])
    await db.commit()
    assert (await _call(db, "GET")).json()["organizations_freed"] == [f"org-{HOME}"]


async def test_ending_it_removes_the_access_and_keeps_the_record_of_the_sale(told) -> None:
    db = await _world(RUNNING)
    await _assign(db, TENANT)
    assert await _held(db)
    response = await _call(db)
    assert response.status_code == 200, response.text
    assert response.json()["rules"] == 1 and response.json()["policies"] == 1
    assert not await _held(db)
    assert await _left(db, TenantAccessPolicy) == await _left(db, TenantPolicyRule) == await _left(db, TenantPolicyAssignment) == []
    assert {b.organization_id for b in await _left(db, OrganizationCluster)} == {HOME, SOLD}
    assert {m.user_email for m in await _left(db, OrganizationMember)} == {OWNER, FOUNDER, TENANT}, "nobody left the organization"

    (row,) = told["rows"]
    assert row["action"] == "organization.purchase.end" and row["target_organization_id"] == SOLD
    assert row["details"]["reason"] == WHY["reason"] and row["details"]["phase_before"] == "active"
    assert "target_host" not in row and TENANT not in str(row), "no host, and people are counted, not named"
    assert told["bounds"] == [CLUSTER], "every worker reads the key limits again"


@pytest.mark.parametrize("term,phase", [(RETENTION, "read_only"), (OVER, "ended")])
async def test_a_purchase_in_retention_or_past_it_can_be_ended_too(told, term: tuple, phase: str) -> None:
    db = await _world(term)
    answer = (await _call(db)).json()
    assert answer["phase"] == phase and answer["rules"] == 1
    assert not await _held(db) and await _left(db, TenantPolicyRule) == []


async def test_pressing_it_twice_answers_the_same_and_is_recorded_once(told) -> None:
    db = await _world(RUNNING)
    first, second = await _call(db), await _call(db)
    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json()["phase"] == "ended" and second.json()["rules"] == 0
    assert len(told["rows"]) == 1


async def test_another_cluster_and_a_local_rule_stay(told) -> None:
    db = await _world(RUNNING)
    await _buy(db, SOLD, cluster="mini-2")
    await _buy(db, SOLD, source="local")
    policy = (await db.execute(select(TenantAccessPolicy).where(TenantAccessPolicy.name.like("%orcahub-mini-2")))).scalar_one()
    db.add(TenantPolicyRule(policy_id=policy.id, cluster_id=CLUSTER, project_name="shop-b", permissions=["view"]))
    await db.commit()
    answer = (await _call(db)).json()
    assert answer["projects"] == ["shop-2", "shop-b"] and (answer["rules"], answer["policies"]) == (2, 1)
    left = {(r.cluster_id, r.project_name) for r in await _left(db, TenantPolicyRule)}
    assert left == {("mini-2", "shop-2"), (CLUSTER, "shop-2")}, "the second is the founder's own local rule"
    assert {p.source for p in await _left(db, TenantAccessPolicy)} == {"orcahub", "local"}
    assert not await _held(db)


async def test_selling_again_brings_it_back(told) -> None:
    db = await _world(RUNNING)
    await _call(db)
    await _buy(db, SOLD)
    assert await _held(db)
    assert await cluster_parties.key_held_by_another_party(db, OWNER, "oak_owner", CLUSTER)


@pytest.mark.parametrize("stamp", [{"registered_by": FOUNDER}, {"granted_by": "ops@example.test"}])
async def test_a_binding_that_is_no_purchase_is_refused(told, stamp: dict) -> None:
    db = await _world(RUNNING, stamp=stamp)
    for method in ("GET", "POST"):
        response = await _call(db, method)
        assert response.status_code == 409 and "Remove the binding" in response.json()["detail"]
    assert len(await _left(db, TenantPolicyRule)) == 1 and told["rows"] == []


async def test_a_cluster_the_organization_does_not_hold_is_not_found(told) -> None:
    db = await _world(RUNNING)
    assert (await _call(db, path=PATH.replace(CLUSTER, "mini-9"))).status_code == 404
    assert (await _call(db, path=PATH.replace(f"/{SOLD}/", "/99/"))).status_code == 404


@pytest.mark.parametrize("group", ["role_partner", "role_tenant", ""])
async def test_only_an_administrator_may_read_or_end_it(told, group: str) -> None:
    db = await _world(RUNNING)
    for method in ("GET", "POST"):
        assert (await _call(db, method, group)).status_code == 403
    assert len(await _left(db, TenantPolicyRule)) == 1


@pytest.mark.parametrize("body", [{}, {"reason": ""}, {"reason": "   "}, {"reason": "x" * 501}])
async def test_a_reason_is_required(told, body: dict) -> None:
    db = await _world(RUNNING)
    assert (await _call(db, json=body)).status_code == 422
    assert len(await _left(db, TenantPolicyRule)) == 1


async def test_read_only_mode_refuses_it_and_still_shows_the_preview(told, monkeypatch) -> None:
    from app.core import dependencies

    monkeypatch.setattr(dependencies, "get_settings", lambda: SimpleNamespace(read_only_mode=True))
    db = await _world(RUNNING)
    assert (await _call(db)).status_code == 403
    assert (await _call(db, "GET")).status_code == 200
    assert len(await _left(db, TenantPolicyRule)) == 1


@pytest.mark.parametrize("term, answered", [(RUNNING, 409), (RETENTION, 409), (OVER, 204)], ids=["running", "retention", "ended"])
async def test_only_an_ended_purchase_can_be_removed(told, term, answered) -> None:
    """The page says "Purchase Ended" until it is read again, also after the cluster was sold anew."""
    db = await _world(term)
    answer = await _call(db, "DELETE", path=f"/organizations/{SOLD}/clusters/{CLUSTER}")
    assert answer.status_code == answered, answer.text
    left = (await db.execute(select(OrganizationCluster).where(OrganizationCluster.organization_id == SOLD))).scalars().all()
    assert bool(left) is (answered == 409)
