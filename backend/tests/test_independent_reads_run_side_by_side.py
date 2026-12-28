"""Reads that do not depend on each other take as long as the slowest, not as long as all of them."""

import contextvars
import threading
from types import SimpleNamespace

import pytest

from app.core.blocking import map_in_threads
from app.routers import my_keys
from app.services import authentik_sync

_scope = contextvars.ContextVar("scope", default=None)


def test_order_and_context_are_kept_and_calls_overlap():
    _scope.set("tenant-a")
    together = threading.Barrier(3, timeout=5)

    def read(item):
        together.wait()  # passes only when all three run at once
        return item, _scope.get()

    assert map_in_threads(read, [3, 1, 2]) == [(3, "tenant-a"), (1, "tenant-a"), (2, "tenant-a")]
    assert map_in_threads(read, []) == []


def test_the_width_is_a_ceiling():
    lock, live, peak = threading.Lock(), [0], [0]

    def read(_item):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        threading.Event().wait(0.01)
        with lock:
            live[0] -= 1

    map_in_threads(read, range(12), width=3)
    assert peak[0] <= 3


def test_a_failure_reaches_the_caller():
    def read(item):
        if item == 2:
            raise RuntimeError("sealed")
        return item

    with pytest.raises(RuntimeError, match="sealed"):
        map_in_threads(read, [1, 2, 3])


def test_a_failure_drops_the_calls_still_waiting():
    """A sealed Vault refuses every key: the caller must not wait for all of them to say so."""
    calls = []

    def read(item):
        calls.append(item)
        threading.Event().wait(0.01)
        raise RuntimeError("sealed")

    with pytest.raises(RuntimeError, match="sealed"):
        map_in_threads(read, range(200), width=2)
    assert len(calls) < 50


@pytest.mark.parametrize("broken,ids,complete", [(None, ["a", "b", "c"], True), ("b", ["a", "c"], False)])
def test_a_key_that_cannot_be_read_makes_the_roster_partial(broken, ids, complete):
    def vault_read(path):
        key = path.split("/")[-2]
        if key == broken:
            raise RuntimeError("no")
        return {"id": key}

    listing = SimpleNamespace(status_code=200, json=lambda: {"data": {"keys": ["a/", "b/", "c/"]}})
    vault = SimpleNamespace(
        vault_addr="", headers={}, session=SimpleNamespace(get=lambda *a, **k: listing), vault_read=vault_read
    )
    keys, whole = my_keys.read_key_roster(vault)
    assert [k["id"] for k in keys] == ids and whole is complete


@pytest.mark.parametrize("status,expected", [
    (200, {"enabled": True, "connected": True}),
    (403, {"enabled": True, "connected": False, "error": "token refused"}),
    (502, {"enabled": True, "connected": False, "error": "HTTP 502"}),
])
async def test_the_role_group_check_asks_for_every_group_at_once(monkeypatch, status, expected):
    asked = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def get(self, _url, params, headers):
            asked.append(params["search"])
            body = {"results": [{"name": params["search"], "pk": params["search"][-1]}]}
            return SimpleNamespace(status_code=status, json=lambda: body)

    monkeypatch.setattr(authentik_sync.httpx, "AsyncClient", lambda **_: Client())
    service = authentik_sync.AuthentikSyncService.__new__(authentik_sync.AuthentikSyncService)
    service.enabled = True
    service.api_url = ""
    service._headers = lambda: {}
    got = await service.get_sync_status()
    assert {k: got[k] for k in expected} == expected
    assert asked == list(authentik_sync.ROLE_GROUPS)
    if status == 200:
        assert set(got["groups"]) == set(authentik_sync.ROLE_GROUPS)
