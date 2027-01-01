"""A worker that dies without cleaning up must not leave sessions listed forever.

A worker killed by the OOM killer or a SIGKILL never runs its cleanup, so its sessions
stay "connected" unless something else can retire them. Each live worker beats its
sessions into Redis with a timestamp.

Freshness is decided by the reader: a snapshot older than the stale window is gone,
whether or not Redis has expired the field, so a delete lost during a Redis blip cannot
strand a session either.
"""

import time

import pytest

from app.services.session_registry import get_session_registry
from app.services.session_tracker import SessionProtocol, get_session_tracker
from tests.session_fakes import install_fake_registry

STALE = 10


def _register(tracker, session_id, instance="web-1"):
    tracker.register(
        session_id=session_id,
        instance_name=instance,
        host="nuc2",
        project="default",
        protocol=SessionProtocol.TERMINAL,
        user_id="u1",
        user_email="a@example.com",
    )


async def test_a_session_that_stops_beating_leaves_the_shared_view():
    install_fake_registry()
    tracker = get_session_tracker()
    registry = get_session_registry()
    _register(tracker, "op-dead")

    live = tracker.live_sessions()

    # a beat from a worker that is still alive
    await registry.publish([s.to_snapshot("w1", time.time()) for s in live], ttl_seconds=STALE)
    snapshots, _ = await registry.fetch(stale_seconds=STALE)
    assert [s["session_id"] for s in snapshots] == ["op-dead"]

    # the worker is killed: its last beat recedes past the stale window and no further
    # beat arrives. The key is still in Redis (nothing deleted it), but it is not live.
    await registry.publish(
        [s.to_snapshot("w1", time.time() - (STALE + 1)) for s in live], ttl_seconds=STALE
    )
    snapshots, degraded = await registry.fetch(stale_seconds=STALE)
    assert snapshots == []
    assert degraded is False
    assert len(registry._client.store["orcastra:sessions:active"]) == 1, (
        "the field must still be present: staleness, not deletion, is what retires it"
    )


async def test_a_redis_without_field_expiry_still_shares_the_sessions():
    """Redis before 7.4 does not know HEXPIRE, and the reader needs no help from it."""
    fake = install_fake_registry()
    fake.refused["hexpire"] = "unknown command 'HEXPIRE', with args beginning with: 'orcastra:sessions:active' '10' "
    tracker, registry = get_session_tracker(), get_session_registry()
    _register(tracker, "op-1")
    for _ in range(2):
        await registry.publish([s.to_snapshot("w1", time.time()) for s in tracker.live_sessions()], ttl_seconds=STALE)
    snapshots, degraded = await registry.fetch(stale_seconds=STALE)
    assert ([s["session_id"] for s in snapshots], degraded) == (["op-1"], False)
    assert fake.key_ttl["orcastra:sessions:active"], "the hash still goes when every worker has"
    await registry.request_stop("nuc2", "op-1", project="default", instance="web-1")
    assert any("op-1" in key for key in fake.store if key != "orcastra:sessions:active"), "a disconnect is passed on"


@pytest.mark.parametrize("command", ["hexpire", "expire"])
async def test_any_other_answer_to_a_beat_is_a_fault(command):
    fake = install_fake_registry()
    fake.refused[command] = "OOM command not allowed when used memory > 'maxmemory'."
    tracker, registry = get_session_tracker(), get_session_registry()
    _register(tracker, "op-1")
    await registry.publish([s.to_snapshot("w1", time.time()) for s in tracker.live_sessions()], ttl_seconds=STALE)
    assert await registry.fetch(stale_seconds=STALE) == ([], True)


async def test_a_transient_redis_error_does_not_stop_the_beat():
    fake = install_fake_registry()
    tracker = get_session_tracker()
    registry = get_session_registry()
    _register(tracker, "op-1")
    live = tracker.live_sessions()

    fake.fail_next = 1
    await registry.publish([s.to_snapshot("w1", time.time()) for s in live], ttl_seconds=STALE)
    assert fake.publishes == 0

    # the breaker holds the next attempt off rather than hammering a sick Redis
    await registry.publish([s.to_snapshot("w1", time.time()) for s in live], ttl_seconds=STALE)
    assert fake.publishes == 0

    # once it closes, publishing resumes; the loop was never killed by the error
    registry._breaker_until = 0.0
    await registry.publish([s.to_snapshot("w1", time.time()) for s in live], ttl_seconds=STALE)
    assert fake.publishes == 1
