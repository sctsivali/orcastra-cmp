"""A guarded fetch ends at a total deadline, however slowly the other end trickles its body.

httpx applies its read timeout to each wait for the next chunk, so a server that sends one byte just
inside that window holds the request open for as long as it likes. /user-preferences/proxy-image is
open to every tenant, so a handful of such URLs could tie up every worker. Each fetch and each
pinned delivery now carries a deadline for the whole exchange.
"""

import asyncio
import socket
import time

import httpx
import pytest

from app.core.safe_http import SafeHTTPError, fetch_guarded, post_pinned

# The public address the rebinding test already uses, so the address guard has one place to know it.
from tests.test_a_guarded_fetch_connects_to_the_address_it_judged import PUBLIC  # noqa: E402


@pytest.fixture(autouse=True)
def public_name(monkeypatch):
    monkeypatch.setattr(
        "app.core.url_safety.socket.getaddrinfo",
        lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, port or 443))],
    )


class _Trickle(httpx.AsyncByteStream):
    async def __aiter__(self):
        for _ in range(50):
            await asyncio.sleep(0.05)
            yield b"x"


def _trickling(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "image/png"}, stream=_Trickle())


def test_a_trickled_body_is_abandoned_at_the_deadline():
    started = time.monotonic()
    with pytest.raises(SafeHTTPError) as caught:
        asyncio.run(
            fetch_guarded(
                "https://slow.example/logo.png", max_bytes=1024,
                transport=httpx.MockTransport(_trickling), total_timeout=0.3,
            )
        )
    assert time.monotonic() - started < 1.5
    assert "did not finish" in str(caught.value)


def test_a_body_inside_the_deadline_is_returned():
    content_type, body = asyncio.run(
        fetch_guarded(
            "https://fast.example/logo.png", max_bytes=1024,
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"ok")), total_timeout=5,
        )
    )
    assert body == b"ok"


def test_a_pinned_delivery_is_held_to_its_deadline_too():
    started = time.monotonic()
    with pytest.raises(SafeHTTPError):
        asyncio.run(
            post_pinned(
                "https://slow.example/hook", content=b"{}", headers={}, max_response_bytes=1024,
                transport=httpx.MockTransport(_trickling), exemptions=(), require_https=True, total_timeout=0.3,
            )
        )
    assert time.monotonic() - started < 1.5


def test_the_default_deadline_is_bounded():
    from app.core import safe_http

    assert 0 < safe_http.DEFAULT_TOTAL_SECONDS <= 60


def test_proxy_image_turns_callers_away_while_its_slots_are_full(monkeypatch):
    from fastapi import HTTPException

    from app.routers import user_preferences as prefs

    async def scenario():
        held = [await prefs._PROXY_IMAGE_SLOTS.acquire() for _ in range(prefs.PROXY_IMAGE_CONCURRENCY)]
        try:
            with pytest.raises(HTTPException) as caught:
                await prefs.proxy_image(prefs.ProxyImageRequest(url="https://img.example/a.png"), None)
            return caught.value
        finally:
            for _ in held:
                prefs._PROXY_IMAGE_SLOTS.release()

    refusal = asyncio.run(scenario())
    assert refusal.status_code == 429


def test_proxy_image_holds_its_fetch_to_a_short_deadline(monkeypatch):
    from app.routers import user_preferences as prefs

    seen = {}

    async def fake_fetch(url, **kwargs):
        seen.update(kwargs)
        return "image/png", b"\x89PNG"

    monkeypatch.setattr(prefs, "fetch_guarded", fake_fetch)
    out = asyncio.run(prefs.proxy_image(prefs.ProxyImageRequest(url="https://img.example/a.png"), None))
    assert out.data.startswith("data:image/png;base64,")
    assert seen["total_timeout"] <= 15


def test_proxy_image_refuses_an_oversized_url():
    from pydantic import ValidationError

    from app.routers import user_preferences as prefs

    with pytest.raises(ValidationError):
        prefs.ProxyImageRequest(url="https://img.example/" + "a" * 5000)
