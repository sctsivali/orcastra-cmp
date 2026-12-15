"""A guest that timed out a credentials read rests for every worker, not only the one it timed out on.

The backend runs WEB_CONCURRENCY workers (4 in the image). With the cooldown in each process's
memory, a guest that held a read for 15 s could be asked again by each of the other workers, so a
slow or hostile guest cost four reads where the rule promised one. The cooldown now lives in the
shared store, keyed by a digest so the store never names the instance, and each process keeps its
own copy for when the store cannot answer.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

import pytest

from app.services.instance_credentials import cooldown

TARGET = ("lab-1", "tenant-a", "web-1")


class _SharedStore:
    """The few Redis calls the cooldown makes, with expiry, shared by every 'worker' in a test."""

    def __init__(self) -> None:
        self.values: Dict[str, Any] = {}
        self.expires: Dict[str, Optional[float]] = {}

    def set(self, key: str, value: Any, ex: Optional[int] = None) -> bool:
        self.values[key] = value
        self.expires[key] = time.monotonic() + ex if ex else None
        return True

    def ttl(self, key: str) -> int:
        if key not in self.values:
            return -2
        until = self.expires.get(key)
        if until is None:
            return -1
        left = until - time.monotonic()
        if left <= 0:
            self.values.pop(key, None)
            return -2
        return int(left) + 1

    def expire(self, key: str, seconds: int) -> bool:
        if key not in self.values:
            return False
        self.expires[key] = time.monotonic() + seconds
        return True


class _DeadStore:
    def __getattr__(self, name: str) -> Any:
        def fail(*args: Any, **kwargs: Any) -> Any:
            raise ConnectionError("redis down")

        return fail


@pytest.fixture(autouse=True)
def _fresh_process() -> Any:
    cooldown.forget_local()
    yield
    cooldown.forget_local()


def _use(monkeypatch: pytest.MonkeyPatch, store: Any) -> None:
    monkeypatch.setattr(cooldown, "_shared_store", lambda: store)


def test_a_cooldown_started_on_one_worker_holds_on_another(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _SharedStore()
    _use(monkeypatch, store)
    cooldown.start(*TARGET)

    cooldown.forget_local()  # another process: nothing of its own in memory
    left = cooldown.seconds_left(*TARGET)
    assert 0 < left <= cooldown.COOLDOWN_SECONDS


def test_the_shared_key_does_not_name_the_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _SharedStore()
    _use(monkeypatch, store)
    cooldown.start(*TARGET)
    (key,) = store.values
    assert key.startswith("orcastra:instance_credentials:cooldown:")
    for part in TARGET:
        assert part not in key


def test_another_instance_is_not_held_back(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _SharedStore())
    cooldown.start(*TARGET)
    assert cooldown.seconds_left("lab-1", "tenant-a", "web-2") == 0


def test_a_key_with_no_expiry_is_given_one_rather_than_resting_the_guest_for_good(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _SharedStore()
    _use(monkeypatch, store)
    cooldown.start(*TARGET)
    (key,) = store.values
    store.expires[key] = None  # an EXPIRE lost after the SET
    cooldown.forget_local()
    assert cooldown.seconds_left(*TARGET) == cooldown.COOLDOWN_SECONDS
    assert store.ttl(key) > 0


def test_while_the_store_is_down_the_worker_still_rests_the_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _DeadStore())
    cooldown.start(*TARGET)
    assert 0 < cooldown.seconds_left(*TARGET) <= cooldown.COOLDOWN_SECONDS


def test_without_a_store_the_worker_rests_the_guest_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, None)
    cooldown.start(*TARGET)
    assert cooldown.seconds_left(*TARGET) > 0


def test_the_local_table_stays_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, None)
    for n in range(cooldown.LOCAL_CAP + 50):
        cooldown.start("lab-1", "p", f"i-{n}")
    assert cooldown.local_size() <= cooldown.LOCAL_CAP
