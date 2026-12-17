"""Mini: a certificate sign-in reaches the operator's sign-in history; a session renewal does not.

The frontend calls /auth/cert-login both to sign an operator in and to renew a session that
expired. Only the call it marks as a first sign-in adds a row, keyed so the row is the one
GET /me/sign-ins reads back for the session's (iss, sub).
"""

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from starlette.requests import Request

from app.core import request_security as rs
from app.editions.mini import tokens
from app.editions.mini.routers import auth as auth_router
from app.models.account_models import AccountSignIn
from app.routers.account_sign_ins import _identity
from app.core.auth import AuthenticatedUser
from tests._sqlite_session import sqlite_session

OPERATOR = SimpleNamespace(uuid="7f3c2a10-0000-4000-8000-000000000001", email="op@example.test")


class _Maker:
    def __init__(self, db):
        self.db = db

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *_):
        return False


def _request(**headers):
    return SimpleNamespace(
        headers={"user-agent": "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0", **headers},
        state=SimpleNamespace(client_ip="203.0.113.9", client_ip_source="x-orcastra-client-ip"),
    )


FRONTEND, NGINX = "10.0.0.4", "10.0.0.7"


def _call(peer: str, **headers) -> Request:
    return Request({
        "type": "http", "method": "POST", "path": "/api/v1/auth/cert-login", "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        "client": (peer, 40000),
    })


@pytest.fixture
def frontend_known():
    rs.set_frontend_peers({FRONTEND})
    yield
    rs.set_frontend_peers(None)


def test_only_a_call_the_frontend_marks_initial_is_a_sign_in(frontend_known):
    assert auth_router._is_first_sign_in(_call(FRONTEND, **{"x-orcastra-sign-in": "initial"}))
    assert not auth_router._is_first_sign_in(_call(FRONTEND))
    assert not auth_router._is_first_sign_in(_call(FRONTEND, **{"x-orcastra-sign-in": "renew"}))


def test_a_browser_mark_through_nginx_adds_no_row(frontend_known):
    # nginx forwards a page's /auth/ call straight here with the proxy secret.
    assert not auth_router._is_first_sign_in(_call(NGINX, **{"x-orcastra-sign-in": "initial"}))


def test_while_the_frontend_is_unknown_no_call_is_a_sign_in():
    # The client-address rule trusts every proxy then; the sign-in mark does not.
    rs.set_frontend_peers(None)
    assert not auth_router._is_first_sign_in(_call(NGINX, **{"x-orcastra-sign-in": "initial"}))
    assert not auth_router._is_first_sign_in(_call(FRONTEND, **{"x-orcastra-sign-in": "initial"}))


async def test_a_first_sign_in_is_one_certificate_row_the_session_reads_back(monkeypatch):
    db = sqlite_session(AccountSignIn)
    monkeypatch.setattr(auth_router, "async_session_maker", _Maker(db))
    token = "header.payload.signature"
    first = await auth_router._record_sign_in(_request(), OPERATOR, token)
    again = await auth_router._record_sign_in(_request(), OPERATOR, token)
    assert first is not None and again == first, "the same token is the same sign-in"
    rows = (await db.execute(select(AccountSignIn))).scalars().all()
    assert len(rows) == 1
    row = rows[0]
    assert (row.method, row.issuer, row.subject, row.email) == ("certificate", tokens.ISSUER, OPERATOR.uuid, OPERATOR.email)
    assert row.client_ip == "203.0.113.9" and "Firefox" in (row.user_agent or "")

    # The session's own principal names the same (iss, sub), so Settings > Account finds the row.
    session = AuthenticatedUser(
        user_id=OPERATOR.email, email=OPERATOR.email, groups=["role_admin"],
        raw_claims={"iss": tokens.ISSUER, "sub": OPERATOR.uuid},
    )
    assert _identity(session) == (tokens.ISSUER, OPERATOR.uuid)


async def test_a_stalled_history_write_gives_up_without_the_row(monkeypatch, caplog):
    class _Stalled(_Maker):
        async def __aenter__(self):
            await asyncio.sleep(60)

    monkeypatch.setattr(auth_router, "async_session_maker", _Stalled(None))
    monkeypatch.setattr(auth_router, "SIGN_IN_RECORD_SECONDS", 0.05)
    assert await auth_router._record_sign_in(_request(), OPERATOR, "t") is None
    assert "TimeoutError" in caplog.text and OPERATOR.email not in caplog.text


async def test_a_history_failure_never_costs_the_sign_in(monkeypatch):
    class _Broken:
        def __call__(self):
            raise RuntimeError("database away")

    monkeypatch.setattr(auth_router, "async_session_maker", _Broken())
    assert await auth_router._record_sign_in(_request(), OPERATOR, "t") is None
