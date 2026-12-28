"""A certificate goes only to the operator, role and access that were checked, whatever changed meanwhile.

Whoever issues a certificate holds its key. Vault takes seconds to sign one, and in that time an
Administrator can promote the operator, give it another organization's access, or remove it. The
certificate that comes back then must not open what the issuer was never allowed to reach.
"""

from types import SimpleNamespace
from typing import Any, Awaitable, Callable, List

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, update

from app.editions.mini import tokens
from app.editions.mini.routers import operators
from app.models.db_models import OrganizationMember
from app.models.mini_identity_models import LocalIdentity, LocalIdentityCertificate
from tests._cluster_access_world import ADMIN, LOCAL, RUNNER, SECOND, STRANGER, TENANT
from tests._mini_world import identity, mini, user, uuid_of, world  # noqa: F401

FINGERPRINT = "a" * 64


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Vault signs a certificate, and `meanwhile` is what another request commits before it answers."""
    state = SimpleNamespace(meanwhile=None, events=[])

    async def issue(email: str, **_options: Any) -> Any:
        if state.meanwhile:
            await state.meanwhile()
        return SimpleNamespace(certificate=SimpleNamespace(
            fingerprint=FINGERPRINT, serial="1", not_after=operators.now_utc() + operators.timedelta(days=30), common_name=email))

    async def recorded(action: str, **_fields: Any) -> str:
        state.events.append(action)
        return "evt"

    monkeypatch.setattr(operators, "issue_bundle", issue)
    monkeypatch.setattr(operators, "bundle_response", lambda bundle, operator_uuid: operator_uuid)
    monkeypatch.setattr(operators, "security_event", recorded)
    return state


def _changed(db: Any, who: str = TENANT, **values: Any) -> Callable[[], Awaitable[None]]:
    """Another session's commit: the operator read before it is stale in this one."""
    async def change() -> None:
        statement = update(LocalIdentity).where(LocalIdentity.email == who).values(**values)
        await db.execute(statement.execution_options(synchronize_session=False))
        if values.get("role") and who == TENANT:  # A promotion revokes what was issued before it.
            await db.execute(update(LocalIdentityCertificate).where(
                LocalIdentityCertificate.identity_id == select(LocalIdentity.id).where(LocalIdentity.email == TENANT).scalar_subquery()
            ).values(status="revoked").execution_options(synchronize_session=False))
        await db.commit()
    return change


async def _joins(db: Any, email: str, organization: int) -> None:
    db.add(OrganizationMember(organization_id=organization, user_email=email, role="tenant"))
    await db.commit()


async def _issued(db: Any) -> int:
    return (await db.execute(select(func.count()).select_from(LocalIdentityCertificate).where(
        LocalIdentityCertificate.fingerprint == FINGERPRINT))).scalar_one()


async def _refused(call: Awaitable[Any]) -> int:
    with pytest.raises(HTTPException) as refusal:
        await call
    return refusal.value.status_code


@pytest.mark.parametrize("role", ["partner", "admin"])
async def test_a_partner_gets_no_certificate_of_a_tenant_promoted_meanwhile(mini, vault, role) -> None:  # noqa: F811
    mini["db"] = db = await world()
    vault.meanwhile = _changed(db, role=role)
    assert await _refused(operators.reissue_certificate(uuid_of(TENANT), user(RUNNER), db)) == 404
    await db.rollback()
    assert await _issued(db) == 0 and vault.events == []


@pytest.mark.parametrize("state", ["revoked", "deleted"])
async def test_nobody_gets_a_certificate_of_an_operator_removed_meanwhile(mini, vault, state) -> None:  # noqa: F811
    mini["db"] = db = await world()
    vault.meanwhile = _changed(db, status=state)
    assert await _refused(operators.reissue_certificate(uuid_of(TENANT), user(ADMIN), db)) == 409
    await db.rollback()
    assert await _issued(db) == 0


async def test_a_partner_gets_no_certificate_of_a_tenant_another_organization_took_in_meanwhile(mini, vault) -> None:  # noqa: F811
    mini["db"] = db = await world()
    vault.meanwhile = lambda: _joins(db, TENANT, SECOND)
    assert await _refused(operators.reissue_certificate(uuid_of(TENANT), user(RUNNER), db)) == 409
    await db.rollback()
    assert await _issued(db) == 0


async def test_with_nothing_changed_the_certificate_is_issued_once(mini, vault) -> None:  # noqa: F811
    mini["db"] = db = await world()
    assert await operators.reissue_certificate(uuid_of(TENANT), user(RUNNER), db) == uuid_of(TENANT)
    assert await _issued(db) == 1 and vault.events == ["identity.certificate_issue"]


async def test_a_partner_does_not_issue_an_address_that_got_access_meanwhile(mini, vault) -> None:  # noqa: F811
    mini["db"] = db = await world()
    vault.meanwhile = lambda: _joins(db, "new@example.com", SECOND)
    body = operators.IssueRequest(email="new@example.com", role="tenant", organization_id=LOCAL)
    assert await _refused(operators.issue_operator(body, user(RUNNER), db)) == 409
    await db.rollback()
    assert await _issued(db) == 0


async def _certificate_revoked(db: Any, who: str) -> None:
    owner = select(LocalIdentity.id).where(LocalIdentity.email == who).scalar_subquery()
    await db.execute(update(LocalIdentityCertificate).where(LocalIdentityCertificate.identity_id == owner)
                     .values(status="revoked").execution_options(synchronize_session=False))
    await db.commit()


@pytest.mark.parametrize("change", [{"status": "revoked"}, {"status": "deleted"}, {"role": "tenant"}, "certificate"])
@pytest.mark.parametrize("asks", ["admin-for-an-admin", "admin-for-a-tenant", "partner-for-a-tenant"])
async def test_an_issuer_who_loses_their_own_access_meanwhile_gets_nothing(mini, vault, asks, change) -> None:  # noqa: F811
    """The session was good when the request began. What comes back would outlive it."""
    mini["db"] = db = await world()
    issuer = RUNNER if asks.startswith("partner") else ADMIN
    vault.meanwhile = (lambda: _certificate_revoked(db, issuer)) if change == "certificate" else _changed(db, issuer, **change)
    if asks == "admin-for-an-admin":
        call = operators.issue_operator(operators.IssueRequest(email="new@example.com", role="admin"), user(issuer), db)
    else:
        call = operators.reissue_certificate(uuid_of(TENANT), user(issuer), db)
    assert await _refused(call) == 401
    await db.rollback()
    assert await _issued(db) == 0 and vault.events == []


@pytest.mark.parametrize("taken", ["another operator", "a deleted operator", "access without an operator"])
async def test_a_partner_hears_the_same_about_every_address_it_does_not_manage(mini, vault, taken) -> None:  # noqa: F811
    mini["db"] = db = await world()
    address = {"another operator": ADMIN, "a deleted operator": STRANGER, "access without an operator": "guest@example.com"}[taken]
    if taken == "a deleted operator":
        await _changed(db, STRANGER, status="deleted")()
    if taken == "access without an operator":
        await _joins(db, address, SECOND)
    # The model takes no address of a reserved domain.
    body = operators.IssueRequest.model_construct(
        email=address, role="tenant", organization_id=LOCAL, ttl_days=None, display_name=None)
    with pytest.raises(HTTPException) as refusal:
        await operators.issue_operator(body, user(RUNNER), db)
    assert (refusal.value.status_code, refusal.value.detail) == (
        409, "That email already has access elsewhere; ask an Administrator to issue it")


async def test_a_partner_is_told_that_its_own_tenant_exists(mini, vault) -> None:  # noqa: F811
    mini["db"] = db = await world()
    body = operators.IssueRequest.model_construct(
        email=TENANT, role="tenant", organization_id=LOCAL, ttl_days=None, display_name=None)
    with pytest.raises(HTTPException) as refusal:
        await operators.issue_operator(body, user(RUNNER), db)
    assert refusal.value.status_code == 409 and "already exists" in refusal.value.detail


# ── renewal ───────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def presented(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The Tenant's own certificate, a day before it expires."""
    now = operators.now_utc()
    certificate = SimpleNamespace(fingerprint=f"{7:064x}", not_before=now - operators.timedelta(days=364),
                                  not_after=now + operators.timedelta(days=1), common_name="c")
    monkeypatch.setattr(operators, "presented_certificate", lambda _request, _settings: certificate)
    return certificate


async def _renews(db: Any) -> Any:
    return await operators.renew_my_certificate(None, user(TENANT), db)


async def _own(db: Any, presented: Any) -> LocalIdentityCertificate:  # noqa: F811
    tenant = await identity(db, TENANT)
    row = (await db.execute(select(LocalIdentityCertificate).where(LocalIdentityCertificate.identity_id == tenant.id))).scalar_one()
    presented.fingerprint = row.fingerprint
    return row


@pytest.mark.parametrize("change", [{"role": "admin"}, {"status": "revoked"}])
async def test_a_renewal_does_not_outlive_a_promotion_or_a_revoke(mini, vault, presented, change) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _own(db, presented)
    vault.meanwhile = _changed(db, **change)
    assert await _refused(_renews(db)) == 403
    await db.rollback()
    assert await _issued(db) == 0


async def test_one_certificate_is_renewed_once_even_twice_at_once(mini, vault, presented) -> None:  # noqa: F811
    mini["db"] = db = await world()
    old = await _own(db, presented)
    identity_id, renewed = old.identity_id, old.id

    async def the_other_tab() -> None:
        db.add(LocalIdentityCertificate(identity_id=identity_id, fingerprint="b" * 64, common_name="c", status="active", renewed_from_id=renewed))
        await db.commit()

    vault.meanwhile = the_other_tab
    assert await _refused(_renews(db)) == 409
    await db.rollback()
    assert await _issued(db) == 0


async def test_a_renewal_works_and_keeps_the_old_certificate_until_the_new_one_is_used(mini, vault, presented) -> None:  # noqa: F811
    mini["db"] = db = await world()
    await _own(db, presented)
    assert await _renews(db) == uuid_of(TENANT)
    assert await _issued(db) == 1
    states: List[str] = [row.status for row in (await db.execute(select(LocalIdentityCertificate).where(
        LocalIdentityCertificate.identity_id == (await identity(db, TENANT)).id))).scalars()]
    assert states == ["active", "active"] and tokens.ISSUER


# ── restoring ─────────────────────────────────────────────────────────────────────────────────

async def test_a_partner_does_not_undo_an_administrators_delete_that_lands_first(mini, vault, monkeypatch) -> None:  # noqa: F811
    """The lock is what makes the second reader wait; what it reads after it has to be current."""
    mini["db"] = db = await world()
    await db.execute(update(LocalIdentity).where(LocalIdentity.email == TENANT).values(status="revoked", status_changed_by_role="partner"))
    await db.commit()
    await identity(db, TENANT)  # Read before the Administrator's delete.
    waited = operators.lock_operators

    async def after_the_delete(*args: Any) -> None:
        await _changed(db, status="deleted", status_changed_by_role="admin")()
        await waited(*args)

    monkeypatch.setattr(operators, "lock_operators", after_the_delete)
    assert await _refused(operators.restore_operator(uuid_of(TENANT), user(RUNNER), db)) == 403
    await db.rollback()
    assert (await identity(db, TENANT)).status == "deleted"
