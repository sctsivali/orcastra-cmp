"""An old configuration list reaches only a caller that said it accepts one.

The console's pages send `Cache-Control: max-stale=N`, show the age and ask again; an API client
that reads once keeps the short window. A list superseded by a change outside the console is served
to the first kind and read again for the second.
"""

import asyncio

import pytest

from app.core import org_scope, single_flight, swr
from app.core.cache import CacheManager
from app.core.request_context import RequestContext, set_request_context
from app.middleware.request_id import accepted_staleness
from tests._loop_probes import SAFETY_TIMEOUT

BASE = "networks:list:e1"
HOUR = swr.CONFIG_MAX_STALE_SECONDS


class _Clock:
    now = 1_000_000.0

    def time(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(swr, "time", fake)
    monkeypatch.setattr("app.core.cache.time.time", fake.time)
    return fake


@pytest.fixture
def cache():
    return CacheManager(redis_url=None)


@pytest.fixture(autouse=True)
def _clean():
    single_flight._last_rebuild.clear()
    swr._refreshing.clear()
    org_scope.set_allowed_clusters(None)
    yield
    for task in swr._refreshing.values():
        task.cancel()
    swr._refreshing.clear()
    set_request_context(None)


def _accept(seconds):
    set_request_context(RequestContext(extra={"max_stale_s": seconds} if seconds else {}))


async def _serve(cache, n, max_stale=HOUR, **kwargs):
    async def build():
        return swr.Built(value={"n": n}, body={"n": n}, fresh_for=180, max_stale=max_stale)

    return await swr.serve(cache=cache, base_key=BASE, fresh=False, build=build, label="networks", **kwargs)


async def _settle():
    tasks = list(swr._refreshing.values())
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks), SAFETY_TIMEOUT)


async def test_an_old_list_is_shown_to_a_page_and_replaced_behind_it(cache, clock):
    await _serve(cache, 1)
    clock.now += 50 * 60
    _accept(HOUR)
    served = await _serve(cache, 2)
    assert served.state == swr.STALE and served.body == {"n": 1} and served.age == pytest.approx(3000)
    await _settle()
    again = await _serve(cache, 3)
    assert again.state == swr.HIT and again.body == {"n": 2}


@pytest.mark.parametrize("accepted,built_for", [(0, HOUR), (HOUR, None), (600, HOUR)])
async def test_the_shorter_of_the_two_limits_wins(cache, clock, accepted, built_for):
    await _serve(cache, 1, max_stale=built_for)
    clock.now += 50 * 60
    _accept(accepted)
    assert (await _serve(cache, 2, max_stale=built_for)).state == swr.MISS


async def test_past_the_hour_even_a_page_waits(cache, clock):
    await _serve(cache, 1)
    clock.now += 180 + HOUR + 1
    _accept(HOUR)
    assert (await _serve(cache, 2)).state == swr.MISS


async def test_a_superseded_list_is_shown_only_to_a_caller_that_accepts_it(cache, clock):
    await _serve(cache, 1)
    clock.now += 5
    cache.supersede("networks")
    clock.now += 1
    _accept(HOUR)
    shown = await _serve(cache, 2)
    assert shown.state == swr.STALE and shown.body == {"n": 1}
    await _settle()
    assert (await _serve(cache, 3)).body == {"n": 2}, "the replacement is newer than the change"

    cache.supersede("networks")
    clock.now += 1
    _accept(0)
    assert (await _serve(cache, 4)).state == swr.MISS


async def test_a_list_superseded_under_another_family_name_is_noticed(cache, clock):
    await _serve(cache, 1, kind="capacity")
    clock.now += 1
    cache.supersede_capacity()
    _accept(0)
    assert (await _serve(cache, 2, kind="capacity")).state == swr.MISS


async def test_a_deleted_list_is_never_shown_old(cache, clock):
    """A write through the console deletes: its reader must see the change."""
    await _serve(cache, 1)
    cache.invalidate_resource_cache("networks")
    _accept(HOUR)
    assert (await _serve(cache, 2)).state == swr.MISS


@pytest.mark.parametrize("header,seconds", [
    ("max-stale=3600", 3600), ("no-transform, max-stale=60", 60), ("Max-Stale = 5", 5),
    ("max-stale", 0), ("max-stale=-1", 0), ("max-stale=1e9", 0), ("max-stale=99999999", 0),
    ("x-max-stale=60", 0), ("no-cache", 0), ("", 0), (None, 0),
])
def test_only_a_bounded_max_stale_is_accepted(header, seconds):
    assert accepted_staleness(header) == seconds
