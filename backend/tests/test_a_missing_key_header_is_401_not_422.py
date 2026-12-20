"""A request without its API key is unauthenticated, so it answers 401, never a validation 422.

The headers used to be required `Header(...)` parameters, so FastAPI refused a request missing
either one with its own 422 before any authentication code ran. A caller then read "your request
is malformed" for what is "you did not authenticate", and the MCP endpoint already answered 401
for the same request. The walk below covers every route that authenticates through
`validate_api_key`, so a new route cannot bring the 422 back.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterator, List, Tuple

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.routers import integrations

FILLER = "a" * 64
KEY_ID = "oak_" + "0" * 16  # shaped like a key id; low entropy so secret scanners pass it


def _depends_on_key(dependant: Any) -> bool:
    for sub in dependant.dependencies:
        if sub.call is integrations.validate_api_key or _depends_on_key(sub):
            return True
    return False


def _key_routes() -> Iterator[Tuple[str, str]]:
    from app.core.public_openapi import _walk_route_paths
    from app.main import app

    for served, route in _walk_route_paths(app):
        if not isinstance(route, APIRoute) or not _depends_on_key(route.dependant):
            continue
        path = re.sub(r"\{[^}]+\}", FILLER, served)
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}) or sorted(route.methods):
            yield method, path


KEY_ROUTES: List[Tuple[str, str]] = sorted(set(_key_routes()))


@pytest.fixture(scope="module")
def http() -> TestClient:
    from app.main import app

    return TestClient(app, raise_server_exceptions=False)


def test_the_walk_finds_every_key_route() -> None:
    # 33 REST routes authenticate with a key; a much smaller count means the walk broke, not
    # that the routes went away.
    assert len(KEY_ROUTES) >= 30, KEY_ROUTES


CASES: Dict[str, Dict[str, str]] = {
    "no headers": {},
    "id only": {"X-API-Key-ID": KEY_ID},
    "secret only": {"X-API-Key-Secret": "not-a-real-secret"},
    "both empty": {"X-API-Key-ID": "", "X-API-Key-Secret": ""},
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_a_request_without_its_key_is_401_on_every_key_route(
    http: TestClient, case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The owner-key routes answer 404 before anything else while their flag is off; on, they
    # authenticate like every other key route.
    monkeypatch.setattr(integrations, "multi_owner_enabled", lambda: True)
    wrong = []
    for method, path in KEY_ROUTES:
        response = http.request(method, path, headers=CASES[case], json={})
        try:
            detail = response.json().get("detail")
        except ValueError:
            detail = None
        if method == "HEAD":
            detail = integrations.MISSING_API_KEY_DETAIL  # a HEAD answer carries no body
        if response.status_code != 401 or detail != integrations.MISSING_API_KEY_DETAIL:
            wrong.append((method, path, response.status_code, response.text[:120]))
    assert wrong == []


def test_a_missing_key_names_both_headers(http: TestClient) -> None:
    response = http.get("/api/v1/integrations/whoami")
    assert response.status_code == 401
    detail = response.json()["detail"]
    assert "X-API-Key-ID" in detail and "X-API-Key-Secret" in detail


def test_a_missing_key_never_reaches_the_key_store(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from fastapi import HTTPException

    reached: List[Any] = []
    monkeypatch.setattr(integrations, "_validate_api_key_blocking", lambda *a: reached.append(a))
    monkeypatch.setattr(integrations, "_cached_key_metadata", lambda digest: reached.append(digest))

    for key_id, secret in ((KEY_ID, None), (None, "secret"), ("", ""), (None, None)):
        with pytest.raises(HTTPException) as refused:
            asyncio.run(integrations.validate_api_key(key_id, secret))
        assert refused.value.status_code == 401
    assert reached == []


def test_the_public_spec_still_documents_the_key_headers() -> None:
    from app.core.public_openapi import build_public_openapi
    from app.main import app

    spec = build_public_openapi(app, api_prefix="/api/v1", base_url="https://api.example.com", version="1.0.0")
    schemes = spec["components"]["securitySchemes"]
    names = {scheme.get("name") for scheme in schemes.values()}
    assert {"X-API-Key-ID", "X-API-Key-Secret"} <= names
    for path_item in spec["paths"].values():
        for operation in path_item.values():
            if not isinstance(operation, dict):
                continue
            for parameter in operation.get("parameters", []):
                # The headers are documented once, as the security scheme, not as optional
                # parameters that would tell an integrator a key is not needed.
                assert parameter.get("name") not in {"X-API-Key-ID", "X-API-Key-Secret"}


def test_a_body_that_is_not_json_still_answers_401_without_a_key(
    http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FastAPI parses a declared JSON body before any dependency, so without the validation
    handler an unauthenticated caller sending broken JSON read 422 instead of 401."""
    monkeypatch.setattr(integrations, "multi_owner_enabled", lambda: True)
    broken = {"content-type": "application/json"}
    wrong = []
    for method, path in KEY_ROUTES:
        if method not in {"POST", "PUT", "PATCH"}:
            continue
        response = http.request(method, path, content=b"{not json", headers=broken)
        if response.status_code != 401:
            wrong.append((method, path, response.status_code))
    assert wrong == []


def test_broken_json_with_a_key_present_is_still_a_validation_answer(http: TestClient) -> None:
    """The handler only answers for a missing key; a caller that sent one reads FastAPI's 422."""
    response = http.post(
        "/api/v1/integrations/raw-proxy",
        content=b"{not json",
        headers={
            "content-type": "application/json",
            "X-API-Key-ID": KEY_ID,
            "X-API-Key-Secret": "secret",
        },
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] == "json_invalid"


def test_a_validation_error_off_the_key_routes_is_untouched(http: TestClient) -> None:
    response = http.post("/api/v1/integrations/validate", content=b"{not json", headers={"content-type": "application/json"})
    assert response.status_code == 422
