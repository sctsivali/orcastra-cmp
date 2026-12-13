"""An email address stays bound to the identity-provider account it first signed in as.

Organization membership is keyed by the `email` claim. A token for the same email from another
account (another `sub` at the same issuer) is refused with 403 and recorded, never matched to the
address's organizations. An Administrator's reset lets the next sign-in bind again.
"""

import asyncio
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException

from app.core import auth
from app.core.auth import AuthenticatedUser
from app.models.db_models import IdentityBinding
from app.services import identity_binding as binding
from tests._sqlite_session import sqlite_session

ISSUER = "https://idp.example/application/o/orcastra/"


@pytest.fixture
def db():
    binding.forget_remembered()
    session = sqlite_session(IdentityBinding)
    yield session
    binding.forget_remembered()


def _sessions(db):
    @asynccontextmanager
    async def factory():
        yield db

    return factory


def _check(db, email, subject):
    return asyncio.run(binding.check(ISSUER, email, subject, sessions=_sessions(db)))


def test_the_first_sign_in_binds_and_the_same_account_passes_again(db):
    _check(db, "Ana@Example.test", "sub-ana")
    binding.forget_remembered()
    _check(db, "ana@example.test", "sub-ana")
    rows = db.sync.query(IdentityBinding).all()
    assert [(r.issuer, r.email, r.subject) for r in rows] == [(ISSUER, "ana@example.test", "sub-ana")]


def test_another_account_with_the_same_email_is_refused(db):
    _check(db, "ana@example.test", "sub-ana")
    with pytest.raises(binding.IdentityMismatch):
        _check(db, "ana@example.test", "sub-mallory")


def test_a_refusal_is_never_answered_from_memory_after_a_reset(db):
    _check(db, "ana@example.test", "sub-ana")
    removed = asyncio.run(binding.reset("ANA@example.test", sessions=_sessions(db)))
    assert removed == 1
    _check(db, "ana@example.test", "sub-ana-recreated")
    with pytest.raises(binding.IdentityMismatch):
        _check(db, "ana@example.test", "sub-ana")


def test_another_issuer_binds_on_its_own(db):
    _check(db, "ana@example.test", "sub-ana")
    asyncio.run(binding.check("https://other-idp.example/", "ana@example.test", "other-sub", sessions=_sessions(db)))


def test_a_token_without_an_email_or_subject_is_not_bound(db):
    _check(db, None, "sub-x")
    _check(db, "x@example.test", None)
    assert db.sync.query(IdentityBinding).count() == 0


def test_a_reset_needs_something_to_reset(db):
    with pytest.raises(ValueError):
        asyncio.run(binding.reset(sessions=_sessions(db)))


def test_reset_all_clears_every_binding(db):
    _check(db, "a@example.test", "1")
    _check(db, "b@example.test", "2")
    assert asyncio.run(binding.reset(everything=True, sessions=_sessions(db))) == 2


# -- the token path ----------------------------------------------------------------------------


def _user(email, subject):
    return AuthenticatedUser(
        user_id=email, email=email, groups=["role_tenant"],
        raw_claims={"iss": ISSUER, "sub": subject, "email": email},
    )


def test_the_token_path_refuses_a_mismatch_with_403_and_records_it(monkeypatch):
    async def mismatch(issuer, email, subject, **kw):
        raise binding.IdentityMismatch(email)

    recorded = []
    monkeypatch.setattr(binding, "check", mismatch)
    monkeypatch.setattr(auth, "_record_identity_mismatch", lambda user, issuer: recorded.append(user.email))
    settings = type("S", (), {"identity_binding_enabled": True})()
    with pytest.raises(HTTPException) as caught:
        asyncio.run(auth.enforce_identity_binding(_user("ana@example.test", "sub-mallory"), settings))
    assert caught.value.status_code == 403
    assert caught.value.detail["code"] == "identity_mismatch"
    assert recorded == ["ana@example.test"]


def test_a_database_that_cannot_answer_refuses_with_503(monkeypatch):
    from sqlalchemy.exc import OperationalError

    async def down(*a, **k):
        raise OperationalError("select", {}, Exception("connection refused"))

    monkeypatch.setattr(binding, "check", down)
    settings = type("S", (), {"identity_binding_enabled": True})()
    with pytest.raises(HTTPException) as caught:
        asyncio.run(auth.enforce_identity_binding(_user("ana@example.test", "sub-ana"), settings))
    assert caught.value.status_code == 503


def test_the_switch_turns_it_off(monkeypatch):
    async def never(*a, **k):
        raise AssertionError("not consulted")

    monkeypatch.setattr(binding, "check", never)
    settings = type("S", (), {"identity_binding_enabled": False})()
    asyncio.run(auth.enforce_identity_binding(_user("ana@example.test", "sub-ana"), settings))


# -- the Administrator's reset -------------------------------------------------------------------


def _caller(group):
    return AuthenticatedUser(user_id=f"{group}:op@example.test", email="op@example.test", groups=[group])


def test_an_admin_resets_an_address_and_it_is_recorded(monkeypatch):
    from app.routers import user_groups

    seen, logged = [], []

    async def fake_reset(address, **kw):
        seen.append(address)
        return 1

    monkeypatch.setattr(binding, "reset", fake_reset)
    monkeypatch.setattr(
        "app.services.activity_logger.get_activity_logger",
        lambda: type("L", (), {"log_activity": lambda self, **kw: logged.append(kw["action"])})(),
    )
    out = asyncio.run(user_groups.reset_sign_in_identity("Ana@Example.test", _caller("role_admin")))
    assert (out.user_email, out.removed, seen) == ("ana@example.test", 1, ["Ana@Example.test"])
    assert logged == ["auth.identity_binding.reset"]


@pytest.mark.parametrize("group", ["role_partner", "role_tenant"])
def test_only_an_admin_resets(monkeypatch, group):
    from app.routers import user_groups

    with pytest.raises(HTTPException) as caught:
        asyncio.run(user_groups.reset_sign_in_identity("ana@example.test", _caller(group)))
    assert caught.value.status_code == 403


def test_a_blank_address_is_refused():
    from app.routers import user_groups

    with pytest.raises(HTTPException) as caught:
        asyncio.run(user_groups.reset_sign_in_identity("  ", _caller("role_admin")))
    assert caught.value.status_code == 422


def test_a_refused_identity_is_recorded_once_a_minute_not_per_request(monkeypatch):
    recorded = []
    monkeypatch.setattr(auth, "_mismatch_recorded", {})
    monkeypatch.setattr(
        "app.services.activity_logger.get_activity_logger",
        lambda: type("L", (), {"log_activity": lambda self, **kw: recorded.append(kw["action"])})(),
    )
    user = _user("ana@example.test", "sub-mallory")
    for _ in range(25):
        auth._record_identity_mismatch(user, ISSUER)
    other = _user("ana@example.test", "sub-eve")
    auth._record_identity_mismatch(other, ISSUER)
    assert recorded == ["auth.identity_mismatch", "auth.identity_mismatch"]
