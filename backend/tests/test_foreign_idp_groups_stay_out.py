"""Groups another application holds in a shared identity provider never leave the token.

One Authentik serves several applications, so a user's groups claim carries memberships that mean
nothing here ("founding-100", "app-cloudinasia-wordpress"). Orcastra keeps only the groups that map
to one of its roles: in the principal, the access and audit logs, and the WebSocket ticket.
"""

import json
import logging
import time
from types import SimpleNamespace
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core import auth
from app.core.auth import AuthenticatedUser
from app.core.config import get_settings
from app.core.rbac import Role, get_highest_role, is_admin, resolve_roles
from app.core.request_context import get_request_context
from app.core.ws_ticket import TicketClaims, WsTarget, claims_for
from app.middleware.access_log import AccessLogMiddleware
from app.middleware.request_id import RequestIdMiddleware
from app.services.migrations.authority import AuthentikAuthorityVerifier, AuthorityResponseError

ISSUER = "https://idp.example.test/application/o/orcastra/"
AUDIENCE = "orcastra-client"
FOREIGN = ["founding-100", "app-cloudinasia-wordpress", "app-partner-wowrack"]


@pytest.fixture
def sign(monkeypatch: pytest.MonkeyPatch):
    """Sign tokens with a key the module's JWKS client already trusts, without a network call."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    jwk["kid"] = "key-a"
    client = auth.JWKSClient()
    client._jwks = {"keys": [jwk]}
    client._jwks_uri = "https://idp.example.test/jwks/"
    client._last_fetched = time.time()
    client._next_attempt = float("inf")
    monkeypatch.setattr(auth, "_jwks_client", client)

    def _sign(groups: Any) -> str:
        claims = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": "user-1",
            "email": "buyer@example.test",
            "exp": int(time.time()) + 300,
        }
        if groups is not ...:
            claims["groups"] = groups
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "key-a"})

    return _sign


def _settings() -> SimpleNamespace:
    return SimpleNamespace(
        auth_enabled=True,
        authentik_issuer=ISSUER,
        authentik_audience=AUDIENCE,
        auth_jwks_cache_ttl=3600,
    )


def _client(actors: list[dict]) -> TestClient:
    app = FastAPI()
    app.dependency_overrides[get_settings] = _settings

    @app.get("/me")
    async def me(user: Any = Depends(auth.get_current_user)) -> dict:
        ctx = get_request_context()
        actors.append(ctx.get_actor() if ctx else {})
        return {"groups": user.groups}

    app.add_middleware(AccessLogMiddleware)
    app.add_middleware(RequestIdMiddleware)
    return TestClient(app, raise_server_exceptions=False)


def test_the_access_log_and_the_audit_actor_name_only_orcastra_groups(sign, caplog) -> None:
    actors: list[dict] = []
    token = sign(["role_tenant", *FOREIGN])

    with caplog.at_level(logging.INFO, logger="orcastra.access"):
        response = _client(actors).get("/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {"groups": ["role_tenant"]}
    (entry,) = [r.access_log_data for r in caplog.records if hasattr(r, "access_log_data")]
    assert entry["user"]["groups"] == ["role_tenant"]
    (actor,) = actors
    assert actor["groups"] == ["role_tenant"]


def test_the_principal_keeps_role_groups_and_their_aliases_in_token_order() -> None:
    user = AuthenticatedUser(
        user_id="u",
        groups=["founding-100", "authentik Admins", "role_tenant", "Everyone", "role_unknown"],
        roles=["role_tenant", "role_unknown"],
    )

    assert user.groups == ["authentik Admins", "role_tenant"]
    assert user.roles == ["role_tenant"]


def test_a_foreign_group_named_after_a_role_grants_nothing() -> None:
    user = AuthenticatedUser(user_id="u", groups=["role_tenant", "app-partner-wowrack", "partner-wowrack"])

    assert get_highest_role(resolve_roles(user)) is Role.TENANT


def test_dropping_foreign_groups_keeps_the_highest_role() -> None:
    user = AuthenticatedUser(user_id="u", groups=[*FOREIGN, "role_tenant", "role_admin"])

    assert is_admin(user)
    assert set(resolve_roles(user)) == {Role.ADMIN, Role.TENANT}


@pytest.mark.parametrize(
    ("claim", "expected"),
    [
        (..., []),
        (None, []),
        ("role_admin", []),
        ({"role_admin": True}, []),
        (7, []),
        ([7, None, "role_partner", {"name": "role_admin"}], ["role_partner"]),
    ],
)
def test_a_groups_claim_of_the_wrong_shape_carries_no_groups(sign, claim: Any, expected: list[str]) -> None:
    user = auth.validate_jwt(sign(claim), _settings())

    assert user.groups == expected
    assert all(isinstance(role, str) for role in user.roles)


def test_a_socket_ticket_stores_only_orcastra_groups(sign) -> None:
    user = auth.validate_jwt(sign(["role_partner", *FOREIGN]), _settings())

    ticket = claims_for("terminal", WsTarget(host="h", project="p", instance="i"), user)
    stored = ticket.to_json()

    assert ticket.groups == ("role_partner",)
    assert ticket.claims["groups"] == ["role_partner"]
    assert not any(name in stored for name in FOREIGN)
    assert TicketClaims.from_json(stored).user().groups == ["role_partner"]


# --- the migration authority reads the user's groups from Authentik itself

API_URL = "https://identity.example/api/v3"
USER_UUID = "2f54d4e3-6029-4e9a-bdec-b93f9880053d"


def _verifier(groups: list[dict]) -> AuthentikAuthorityVerifier:
    record = {
        "uuid": USER_UUID,
        "uid": "a" * 64,
        "email": "operator@example.com",
        "is_active": True,
        "groups_obj": groups,
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"pagination": {"count": 1}, "results": [record]})

    settings = SimpleNamespace(
        authentik_issuer="https://identity.example/application/o/orcastra/",
        authentik_api_url=API_URL,
        authentik_api_token="token",
        debug=False,
    )
    return AuthentikAuthorityVerifier(settings, transport=httpx.MockTransport(handler))


def _operator() -> AuthenticatedUser:
    return AuthenticatedUser(
        user_id="operator@example.com",
        email="operator@example.com",
        groups=["role_partner"],
        raw_claims={
            "iss": "https://identity.example/application/o/orcastra/",
            "sub": USER_UUID,
            "email": "operator@example.com",
        },
    )


async def test_an_oddly_named_foreign_group_does_not_block_a_migration() -> None:
    verifier = _verifier(
        [
            {"name": "role_partner"},
            {"name": " founding-100 "},
            {"name": "x" * 300},
            {"name": "tab\tseparated"},
            {"name": ""},
        ]
    )

    current = await verifier.pin_user(_operator())

    assert current.role is Role.PARTNER
    assert current.mapped_groups == ("role_partner",)


@pytest.mark.parametrize("name", [" role_admin", "role_admin ", "ROLE_PARTNER\n"])
async def test_a_malformed_role_group_still_fails_closed(name: str) -> None:
    verifier = _verifier([{"name": name}])

    with pytest.raises(AuthorityResponseError) as raised:
        await verifier.pin_user(_operator())

    assert raised.value.code == "authentik_groups_invalid"


def test_the_ticket_body_is_json_without_foreign_names() -> None:
    user = AuthenticatedUser(user_id="u", groups=["role_tenant", *FOREIGN], raw_claims={"groups": ["role_tenant", *FOREIGN]})

    body = json.loads(claims_for("console", WsTarget(), user).to_json())

    assert body["groups"] == ["role_tenant"]
    assert body["claims"]["groups"] == ["role_tenant"]
