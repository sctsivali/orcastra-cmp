"""Mini stores which operator an address belongs to, as CMP does for an identity provider's account.

Answering an access request compares the person who asked with the account stored for their address
(services/cluster_access/common.identity_changed). Without that row every approval was refused.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core import config
from app.editions.mini import identities, tokens
from app.editions.mini import verifier as verifier_module
from app.models.cluster_access_models import FULL, VIEW, ClusterViewer
from app.models.db_models import IdentityBinding
from app.services import identity_binding
from app.services.cluster_access import requests
from tests._cluster_access_world import ASKER, RUNNER
from tests._mini_world import mini, user, world  # noqa: F401
from tests.test_mini_auth import _cert, _Conn, _snapshot, _token, mini_env  # noqa: F401

ALICE = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Identity binding on, in the database of the test."""
    holder: dict = {}

    @asynccontextmanager
    async def session() -> Any:
        yield holder["db"]

    monkeypatch.setattr(config.get_settings(), "identity_binding_enabled", True)
    monkeypatch.setattr(identity_binding, "_default_sessions", lambda: session)
    identity_binding.forget_remembered()
    yield holder
    identity_binding.forget_remembered()


async def _sign_in(monkeypatch: pytest.MonkeyPatch, **change: Any) -> Any:
    pem = _cert()
    token, presented = _token(pem, role="partner")

    async def snapshot(_uuid: str) -> Any:
        return _snapshot(presented.fingerprint, role="partner", **change)

    monkeypatch.setattr(identities, "snapshot_by_uuid", snapshot)
    settings = SimpleNamespace(identity_binding_enabled=True)
    return await verifier_module.CertificateTokenVerifier().verify(token, settings, _Conn(pem))


async def test_the_first_request_of_a_session_stores_the_operator_behind_the_address(
    monkeypatch, mini, mini_env, bound,  # noqa: F811
) -> None:
    bound["db"] = db = await world()
    await _sign_in(monkeypatch)
    row = (await db.execute(select(IdentityBinding).where(IdentityBinding.email == "alice@example.org"))).scalar_one()
    assert (row.issuer, row.subject) == (tokens.ISSUER, ALICE)


async def test_a_refused_session_stores_nothing(monkeypatch, mini, mini_env, bound) -> None:  # noqa: F811
    bound["db"] = db = await world()
    with pytest.raises(HTTPException):
        await _sign_in(monkeypatch, status="revoked")
    assert (await db.execute(select(IdentityBinding).where(IdentityBinding.issuer == tokens.ISSUER))).first() is None


async def test_an_address_bound_to_another_operator_is_refused(monkeypatch, mini, mini_env, bound) -> None:  # noqa: F811
    bound["db"] = db = await world()
    db.add(IdentityBinding(issuer=tokens.ISSUER, email="alice@example.org", subject="somebody-else"))
    await db.commit()
    with pytest.raises(HTTPException) as refused:
        await _sign_in(monkeypatch)
    assert refused.value.status_code == 403


@pytest.mark.parametrize("level", [VIEW, FULL])
async def test_a_request_of_a_signed_in_operator_can_be_approved(mini, bound, level) -> None:  # noqa: F811
    mini["db"] = bound["db"] = db = await world()
    asker = user(ASKER)
    asked = await requests.create(db, asker, "lab")
    await identity_binding.check(tokens.ISSUER, asker.email, asker.raw_claims["sub"])
    answered = await requests.approve(db, user(RUNNER), asked.id, level)
    assert answered.state == "approved"
    assert bool((await db.execute(select(ClusterViewer.id))).first()) == (level == VIEW)


def test_the_wording_of_a_refusal_never_names_a_page_mini_does_not_have() -> None:
    from app.editions import mini as edition

    assert "/api/v1/user-groups" in edition.BLOCKED
    assert "Settings > User" not in verifier_module.IDENTITY_MISMATCH
