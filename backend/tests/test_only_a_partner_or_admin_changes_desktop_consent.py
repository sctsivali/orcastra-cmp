"""Only a Partner who belongs to the organization, or an Administrator, changes its desktop consent.

On an OrcaHub organization the roster holds every buyer (routers/organizations.py lists members per
caller for that reason), and the consent is organization-wide: one buyer switching it on would open
the other buyers' screens and guests to an add-on. Every member still reads it.
"""

import asyncio

import pytest
from fastapi import HTTPException

from app.core.auth import AuthenticatedUser
from app.routers import desktop_policy as route
from app.services.desktop_policy import DesktopConsent


def _user(group: str) -> AuthenticatedUser:
    return AuthenticatedUser(user_id=f"{group}:u@example.test", email="u@example.test", groups=[group])


@pytest.fixture
def stubs(monkeypatch):
    calls = {"set": 0}

    async def member(org_id, user, db):
        return None

    async def set_consent(db, org_id, **kwargs):
        calls["set"] += 1
        return DesktopConsent(enabled=kwargs["enabled"], allow_input=False, allow_clipboard=False, allow_guest_access=False)

    async def get_consent(db, org_id):
        return DesktopConsent(enabled=True, allow_input=False, allow_clipboard=False, allow_guest_access=False)

    monkeypatch.setattr(route, "_assert_member", member)
    monkeypatch.setattr(route, "set_consent", set_consent)
    monkeypatch.setattr(route, "get_consent", get_consent)
    monkeypatch.setattr(route.activity_logger, "log_activity", lambda **kw: None)
    return calls


def _put(user):
    body = route.DesktopControlPolicyRequest(enabled=True)
    return asyncio.run(route.set_policy(7, body, user, None))


def test_a_tenant_member_is_refused_and_nothing_is_written(stubs):
    with pytest.raises(HTTPException) as caught:
        _put(_user("role_tenant"))
    assert caught.value.status_code == 403
    assert "Partner" in caught.value.detail and "Administrator" in caught.value.detail
    assert stubs["set"] == 0


@pytest.mark.parametrize("group", ["role_partner", "role_admin"])
def test_a_partner_member_or_an_admin_sets_it(stubs, group):
    assert _put(_user(group)).enabled is True
    assert stubs["set"] == 1


def test_a_tenant_member_still_reads_it(stubs):
    out = asyncio.run(route.read_policy(7, _user("role_tenant"), None))
    assert out.enabled is True


def test_a_non_member_is_answered_404_before_the_tier_is_judged(monkeypatch, stubs):
    async def stranger(org_id, user, db):
        raise HTTPException(status_code=404, detail="Organization not found")

    monkeypatch.setattr(route, "_assert_member", stranger)
    with pytest.raises(HTTPException) as caught:
        _put(_user("role_tenant"))
    assert caught.value.status_code == 404
