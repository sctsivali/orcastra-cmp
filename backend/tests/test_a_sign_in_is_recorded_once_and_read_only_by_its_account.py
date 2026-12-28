"""Settings > Account: each sign-in is recorded once and read back only by the account it belongs to.

The real routes under /me/sign-ins run on in-memory SQLite with the real store. The frontend
reports a sign-in from the OAuth callback with the token it was just given; a repeat, a replay of
an old token or a refreshed token of the same session adds nothing. The address is kept only when
a trusted proxy named it. An Administrator sees the latest time per member in User Groups, a
Partner does not.
"""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.auth import AuthenticatedUser, get_current_user
from app.core.database import get_db
from app.models.account_models import AccountSignIn
from app.models.db_models import Organization, OrganizationMember
from app.routers import account_sign_ins as router_module
from app.routers import user_groups
from app.services import account_sign_ins as store
from tests._sqlite_session import org_tables, sqlite_session

ISSUER = "https://idp.example.test/application/o/orcastra/"
BASE = "/api/v1/me/sign-ins"


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def _user(email: str = "ana@example.test", sub: str = "sub-ana", **claims: Any) -> AuthenticatedUser:
    payload: Dict[str, Any] = {"iss": ISSUER, "sub": sub, "email": email, "iat": _now(), "auth_time": _now() - 5}
    payload.update(claims)
    return AuthenticatedUser(user_id=email, email=email, groups=["role_tenant"], raw_claims=payload)


class _Audit:
    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []

    def log_activity(self, **record: Any) -> str:
        self.records.append(record)
        return "evt"


class World:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.db = sqlite_session(AccountSignIn)
        self.user: Optional[AuthenticatedUser] = _user()
        self.audit = _Audit()
        monkeypatch.setattr(router_module, "get_activity_logger", lambda: self.audit)
        app = FastAPI()

        @app.middleware("http")
        async def client_ip(request: Request, call_next):  # what middleware/request_id.py sets
            request.state.client_ip = request.headers.get("x-test-ip", "10.0.0.5")
            request.state.client_ip_source = request.headers.get("x-test-ip-source", "direct")
            return await call_next(request)

        async def db():
            yield self.db

        app.include_router(router_module.router, prefix="/api/v1")
        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[get_db] = db
        self.http = TestClient(app)

    def report(self, token: str = "token-a", **headers: str):
        return self.http.post(BASE, headers={"Authorization": f"Bearer {token}", **headers})

    async def rows(self) -> List[AccountSignIn]:
        return list((await self.db.execute(select(AccountSignIn))).scalars().all())


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    return World(monkeypatch)


async def test_a_sign_in_is_one_row_however_often_it_is_reported(world: World) -> None:
    world.user = _user(sid="idp-session-1", jti="jti-1")
    first = world.report()
    assert first.status_code == 200, first.text
    assert first.json()["recorded"] is True and first.headers["cache-control"] == "no-store"

    # The same session again, and a token refreshed in the same session (new jti, same sid).
    assert world.report().json() == {"id": first.json()["id"], "recorded": False}
    world.user = _user(sid="idp-session-1", jti="jti-2")
    assert world.report(token="token-b").json() == {"id": first.json()["id"], "recorded": False}

    assert len(await world.rows()) == 1
    assert [r["action"] for r in world.audit.records] == ["auth.login"], "one audit line per sign-in"
    assert world.audit.records[0]["event_id"] == f"auth.login:{first.json()['id']}"
    assert world.audit.records[0]["actor_user_id"] == "ana@example.test"


async def test_a_new_session_is_a_new_row(world: World) -> None:
    world.user = _user(sid="s-1")
    a = world.report().json()["id"]
    world.user = _user(sid="s-2")
    b = world.report().json()["id"]
    assert a != b and len(await world.rows()) == 2


async def test_without_a_session_id_the_moment_of_authentication_decides(world: World) -> None:
    signed_in = _now() - 40
    world.user = _user(auth_time=signed_in, jti="first-grant")
    first = world.report(token="t-1").json()
    # The same session refreshed: a new token and jti, the same auth_time.
    world.user = _user(auth_time=signed_in, jti="refresh-grant")
    assert world.report(token="t-2").json() == {"id": first["id"], "recorded": False}
    world.user = _user(auth_time=signed_in + 600, jti="next-sign-in")
    assert world.report(token="t-3").json()["recorded"] is True
    assert len(await world.rows()) == 2


async def test_with_no_session_claims_at_all_the_token_decides(world: World) -> None:
    world.user = _user(auth_time=None)
    world.user.raw_claims.pop("auth_time")
    assert world.report(token="t-1").json()["recorded"] is True
    assert world.report(token="t-1").json()["recorded"] is False
    assert world.report(token="t-2").json()["recorded"] is True


@pytest.mark.parametrize("age", [301, 3600], ids=["just-past-five-minutes", "an-hour-old"])
async def test_an_old_token_cannot_report_a_sign_in(world: World, age: int) -> None:
    world.user = _user(iat=_now() - age)
    answer = world.report()
    assert answer.status_code == 409 and answer.json()["detail"]["code"] == "sign_in_token_not_fresh"
    assert await world.rows() == [] and world.audit.records == []


async def test_a_token_from_the_future_or_without_iat_is_refused(world: World) -> None:
    world.user = _user(iat=_now() + 600)
    assert world.report().status_code == 409
    world.user = _user(iat="soon")
    assert world.report().status_code == 409
    assert await world.rows() == []


async def test_the_address_is_kept_only_when_a_trusted_proxy_named_it(world: World) -> None:
    world.user = _user(sid="direct")
    world.report(**{"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/133.0"})
    world.user = _user(sid="proxied")
    world.report(**{"x-test-ip": "203.0.113.7", "x-test-ip-source": "x-orcastra-client-ip"})
    rows = {r.id: r for r in await world.rows()}
    by_ip = sorted(((r.client_ip, r.ip_source) for r in rows.values()), key=lambda pair: pair[0] or "")
    assert by_ip == [(None, None), ("203.0.113.7", "x-orcastra-client-ip")], (
        "the frontend container's own address is never shown as the person's"
    )


async def test_the_browser_claim_is_stripped_and_capped(world: World) -> None:
    world.report(**{"User-Agent": "Agent\x07" + "x" * 400})
    (row,) = await world.rows()
    assert row.user_agent is not None and len(row.user_agent) == 256 and "\x07" not in row.user_agent


async def test_signed_in_at_is_the_identity_providers_auth_time(world: World) -> None:
    auth_time = _now() - 30
    world.user = _user(auth_time=auth_time)
    world.report()
    (row,) = await world.rows()
    assert int(store.aware(row.signed_in_at).timestamp()) == auth_time


async def test_an_account_reads_only_its_own_history_newest_first(world: World) -> None:
    world.user = _user(sid="old", auth_time=_now() - 600)
    world.report()
    world.user = _user(sid="new", auth_time=_now() - 60)
    world.report()
    world.user = _user(email="bo@example.test", sub="sub-bo", sid="bo")
    world.report()

    world.user = _user(sid="any")
    mine = world.http.get(BASE)
    assert mine.status_code == 200 and mine.headers["cache-control"] == "no-store, private"
    items = mine.json()["items"]
    assert len(items) == 2 and items[0]["signed_in_at"] > items[1]["signed_in_at"]
    assert mine.json()["retention_days"] == 365
    assert all(i["method"] == "identity_provider" for i in items)


async def test_an_address_rebound_to_another_account_does_not_inherit_the_history(world: World) -> None:
    world.user = _user(sid="before-rebind")
    world.report()
    # An Administrator reset the binding; the address now signs in as a different IdP account.
    world.user = _user(sub="sub-someone-else", sid="after")
    assert world.http.get(BASE).json()["items"] == [], "nothing of the previous account"
    world.report()
    assert len(world.http.get(BASE).json()["items"]) == 1, "only the new account's own sign-in"


async def test_history_stops_at_the_retention(world: World) -> None:
    world.report()
    old = AccountSignIn(
        id="00000000-0000-0000-0000-000000000001", issuer=ISSUER, subject="sub-ana", email="ana@example.test",
        signed_in_at=datetime.now(timezone.utc) - timedelta(days=400), recorded_at=datetime.now(timezone.utc),
    )
    world.db.add(old)
    await world.db.commit()
    assert len(world.http.get(BASE).json()["items"]) == 1


async def test_a_caller_with_no_role_neither_reports_nor_reads(world: World) -> None:
    world.user = AuthenticatedUser(
        user_id="x@example.test", email="x@example.test", groups=["some-other-app"],
        raw_claims={"iss": ISSUER, "sub": "sub-x", "iat": _now()},
    )
    assert world.report().status_code == 403
    assert world.http.get(BASE).status_code == 403
    assert await world.rows() == []


async def test_a_limit_outside_the_range_is_refused(world: World) -> None:
    assert world.http.get(f"{BASE}?limit=0").status_code == 422
    assert world.http.get(f"{BASE}?limit=101").status_code == 422


# ── User Groups: the latest sign-in per member, for an Administrator only ────────────────────

async def _roster():
    db = sqlite_session(*org_tables(), AccountSignIn)
    db.add(Organization(id=1, name="Local", slug="local", source="local", created_by="p@example.test", is_active=True))
    await db.commit()
    db.add_all([
        OrganizationMember(organization_id=1, user_email="p@example.test", role="partner"),
        OrganizationMember(organization_id=1, user_email="Ana@Example.test", role="tenant"),
    ])
    now = datetime.now(timezone.utc)
    for i, days in enumerate((3, 1)):
        db.add(AccountSignIn(
            id=f"00000000-0000-0000-0000-00000000001{i}", issuer=ISSUER, subject="sub-ana",
            email="ana@example.test", signed_in_at=now - timedelta(days=days), recorded_at=now,
        ))
    await db.commit()
    return db, now


async def test_an_administrator_sees_each_members_latest_sign_in() -> None:
    db, now = await _roster()
    admin = AuthenticatedUser(user_id="ops", email="ops@example.test", groups=["role_admin"])
    listed = {e.user_email: e for e in await user_groups.list_user_groups(user=admin, db=db)}
    latest = listed["Ana@Example.test"].last_sign_in_at
    assert latest is not None and abs((store.aware(latest) - (now - timedelta(days=1))).total_seconds()) < 1
    assert listed["p@example.test"].last_sign_in_at is None, "never signed in reads as nothing"


async def test_a_partner_reads_no_sign_in_times(monkeypatch: pytest.MonkeyPatch) -> None:
    db, _ = await _roster()

    async def runs(_db: Any, _email: str) -> set:
        return {1}

    monkeypatch.setattr(user_groups, "run_rosters", runs)
    partner = AuthenticatedUser(user_id="p", email="p@example.test", groups=["role_partner"])
    listed = await user_groups.list_user_groups(user=partner, db=db)
    assert listed and all(e.last_sign_in_at is None for e in listed)
    assert not any("account_sign_ins" in str(s) for s in db.statements), "a Partner's list never reads them"


async def test_the_roster_still_answers_when_the_times_cannot_be_read() -> None:
    db = sqlite_session(*org_tables())  # no account_sign_ins table at all
    db.add(Organization(id=1, name="Local", slug="local", source="local", created_by="x", is_active=True))
    await db.commit()
    db.add(OrganizationMember(organization_id=1, user_email="t@example.test", role="tenant"))
    await db.commit()
    admin = AuthenticatedUser(user_id="ops", email="ops@example.test", groups=["role_admin"])
    listed = await user_groups.list_user_groups(user=admin, db=db)
    assert [e.user_email for e in listed] == ["t@example.test"] and listed[0].last_sign_in_at is None
