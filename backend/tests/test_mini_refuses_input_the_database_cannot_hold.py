"""A value the database cannot store is the caller's mistake (422), not an error of the server."""

from typing import Any, Optional

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.editions.mini.routers import operator_access, operators
from tests._cluster_access_world import ADMIN
from tests._mini_world import user

NUL, HUGE = "%00", 2**31


def _app() -> FastAPI:
    """Mini's own routes for an Administrator, with no database behind them."""
    app = FastAPI()
    for router in (operators.router, operator_access.router):
        app.include_router(router)
        for route in router.routes:
            assert isinstance(route, APIRoute)
            for needed in route.dependant.dependencies:
                app.dependency_overrides[needed.call] = lambda: user(ADMIN)
    return app


@pytest.mark.parametrize("method, path, body", [
    ("GET", f"/operators/issued-certificates?email={NUL}", None),
    ("GET", f"/operators/issued-certificates?email=a@example.org&organization_id={HUGE}", None),
    ("GET", "/operators/issued-certificates?email=a@example.org&organization_id=0", None),
    ("PUT", f"/operators/some-uuid/organizations/{HUGE}", {"role": "tenant"}),
    ("DELETE", f"/operators/organizations/{HUGE}/members/a@example.org", None),
    ("POST", "/operators", {"email": "a@example.org", "role": "tenant", "display_name": "a\x00b"}),
    ("POST", "/operators", {"email": "a@example.org", "role": "tenant", "organization_id": HUGE}),
    ("PATCH", "/operators/some-uuid", {"display_name": "a\nb"}),
])
async def test_it_is_refused_before_the_database(method: str, path: str, body: Optional[Any]) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=_app()), base_url="http://mini") as client:
        answer = await client.request(method, path, json=body)
    assert answer.status_code == 422, answer.text
