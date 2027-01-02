"""A redirect of the API names a path, so a caller on https stays on https.

TLS ends in front of the backend, which therefore sees http on every call. Starlette answers a path
with a slash too many by redirecting to a full address built from what it sees, and a client that
follows it sends the same API key secret once more, without encryption.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import RedirectResponse, Response

from app.main import create_app
from app.middleware.relative_redirect import RelativeRedirectMiddleware

SECRET = {"X-API-Key-ID": "k", "X-API-Key-Secret": "s", "Host": "api.example.org"}


@pytest.fixture(scope="module")
def product() -> TestClient:
    return TestClient(create_app(), follow_redirects=False)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.add_middleware(RelativeRedirectMiddleware)

    @app.get("/items")
    async def items() -> str:
        return "ok"

    @app.get("/go")
    async def go(to: str) -> Response:
        # RedirectResponse would encode a backslash; the rule must not depend on that.
        return Response(status_code=302, headers={"location": to})

    @app.get("/made")
    async def made() -> RedirectResponse:
        return RedirectResponse("http://api.example.org/items", status_code=201)

    return TestClient(app, follow_redirects=False)


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("path", ["/api/v1/mcp", "/api/v1/clusters", "/api/v1/organizations"])
def test_the_product_answers_a_slash_too_many_with_a_path(product: TestClient, method: str, path: str) -> None:
    answer = product.request(method, f"{path}/?page=2", headers=SECRET)
    assert answer.status_code == 307
    assert answer.headers["location"] == f"{path}?page=2"


def test_a_host_with_a_port_is_recognised(client: TestClient) -> None:
    answer = client.get("/items/", headers={"Host": "mini.example.org:6969"})
    assert (answer.status_code, answer.headers["location"]) == (307, "/items")


@pytest.mark.parametrize("target", [
    "https://idp.example.net/authorize?x=1",
    "http://api.example.org.evil.example/items",
    "https://api.example.org/items",
    "/items",
])
def test_an_address_elsewhere_is_left_alone(client: TestClient, target: str) -> None:
    assert client.get("/go", params={"to": target}, headers=SECRET).headers["location"] == target


@pytest.mark.parametrize("rest", ["//evil.example/x", "/\\evil.example/x"])
def test_a_path_a_browser_reads_as_another_host_stays_absolute(client: TestClient, rest: str) -> None:
    answer = client.get("/go", params={"to": f"http://api.example.org{rest}"}, headers=SECRET)
    assert answer.headers["location"].startswith("http://api.example.org/")


def test_a_location_that_is_no_redirect_is_left_alone(client: TestClient) -> None:
    assert client.get("/made", headers=SECRET).headers["location"] == "http://api.example.org/items"


def test_following_the_redirect_still_works(client: TestClient) -> None:
    assert client.get("/items/", follow_redirects=True).json() == "ok"
