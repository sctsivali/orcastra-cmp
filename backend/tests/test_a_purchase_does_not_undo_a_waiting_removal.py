"""OrcaHub grants a buyer access by address, at a purchase and again at every change of its term.

While a removal of that person waits for OrcaHub, such a grant must not bring them back. OrcaHub is told
no, keeps the grant pending and asks again, so a purchase is late and never lost.
"""

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from app.models.db_models import Organization, OrganizationMember, TenantPolicyAssignment, TenantPolicyRule
from app.models.member_removal_models import REFUSED, TAKEN, MemberRemoval
from app.routers import integrations
from app.services.cluster_access.common import now
from tests.test_provision_records_the_term_dates_it_is_sent import (  # noqa: F401
    BUYER1, BUYER_LOGIN, hub, provision, provision_body, sale, world, world_db,
)

SECOND = "second-buyer@example.test"


async def _emails(db: Any) -> list:
    return sorted((await db.execute(select(OrganizationMember.user_email))).scalars().all())


async def _assigned(db: Any) -> list:
    return sorted((await db.execute(
        select(OrganizationMember.user_email)
        .join(TenantPolicyAssignment, TenantPolicyAssignment.org_member_id == OrganizationMember.id)
    )).scalars().all())


async def _sold_then_removed(**over: Any) -> Any:
    db = world_db()
    first = await provision(db, provision_body(BUYER1, [BUYER_LOGIN], permissions=["view"]))
    assert first.status_code == 200, first.text
    org_id = await db.scalar(select(Organization.id).where(Organization.external_id == BUYER1))
    member = (await db.execute(select(OrganizationMember))).scalars().one()
    for row in (await db.execute(select(TenantPolicyAssignment))).scalars().all():
        await db.delete(row)
    await db.delete(member)
    db.add(MemberRemoval(organization_id=org_id, user_email=BUYER_LOGIN.upper(), requested_by="x",
                         requested_at=now(), **over))
    await db.commit()
    return db


async def test_a_grant_for_someone_whose_removal_waits_is_refused_and_writes_nothing(sale) -> None:  # noqa: F811
    db = await _sold_then_removed()
    answer = await provision(db, provision_body(BUYER1, [BUYER_LOGIN], permissions=["view", "operate"]))
    assert answer.status_code == 409 and answer.json()["detail"]["error"] == "member_removal_pending"
    assert await _emails(db) == []
    assert (await db.execute(select(TenantPolicyRule.permissions))).scalars().all() == [["view"]]


async def test_the_others_on_the_same_grant_still_get_in(sale) -> None:  # noqa: F811
    db = await _sold_then_removed()
    answer = await provision(db, provision_body(BUYER1, [BUYER_LOGIN, SECOND]))
    assert answer.status_code == 200, answer.text
    assert answer.json()["members_left_out"] == [BUYER_LOGIN.lower()]
    assert await _emails(db) == [SECOND]
    assert await _assigned(db) == [SECOND]


async def test_a_leftover_row_of_somebody_removed_gets_no_policy(sale) -> None:  # noqa: F811
    """The address is matched in any letter case, so an older row in another case is left alone too."""
    db = await _sold_then_removed()
    org_id = await db.scalar(select(Organization.id).where(Organization.external_id == BUYER1))
    db.add(OrganizationMember(organization_id=org_id, user_email=BUYER_LOGIN, role="tenant"))
    await db.commit()
    assert (await provision(db, provision_body(BUYER1, [BUYER_LOGIN, SECOND]))).status_code == 200
    assert await _assigned(db) == [SECOND]


@pytest.mark.parametrize("ago, status", [(5, 409), (120, 200)], ids=["was-running", "after-it"])
async def test_a_grant_older_than_the_removal_orcahub_took_is_refused(sale, ago: int, status: int) -> None:  # noqa: F811
    db = await _sold_then_removed(state=TAKEN, settled_at=now() - timedelta(seconds=ago))
    answer = await provision(db, provision_body(BUYER1, [BUYER_LOGIN]))
    assert answer.status_code == status, answer.text


async def test_once_orcahub_refused_the_removal_the_grant_goes_in(sale) -> None:  # noqa: F811
    db = await _sold_then_removed(state=REFUSED)
    answer = await provision(db, provision_body(BUYER1, [BUYER_LOGIN]))
    assert answer.status_code == 200, answer.text
    assert await _emails(db) == [BUYER_LOGIN]


async def test_a_removal_that_lands_while_the_cluster_is_checked_still_wins(sale, monkeypatch) -> None:  # noqa: F811
    """The check reads the cluster and takes seconds, so who was removed is read again after it."""
    db = world_db()
    assert (await provision(db, provision_body(BUYER1, [BUYER_LOGIN]))).status_code == 200
    org_id = await db.scalar(select(Organization.id).where(Organization.external_id == BUYER1))
    before = await _emails(db)

    async def _checked(*_a: Any, **_k: Any) -> None:
        db.add(MemberRemoval(organization_id=org_id, user_email=SECOND, requested_by="x", requested_at=now()))
        await db.commit()

    monkeypatch.setattr(integrations, "assert_purchase_reach_safe", _checked)
    answer = await provision(db, {**provision_body(BUYER1, [SECOND]), "project_name": "another-project"})
    assert answer.status_code == 409 and answer.json()["detail"]["error"] == "member_removal_pending"
    assert await _emails(db) == before
