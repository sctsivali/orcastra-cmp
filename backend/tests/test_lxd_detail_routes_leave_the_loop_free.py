"""A slow cluster never stalls the event loop on the network, profile, pool and NIC routes.

Every one of these handlers used to obtain its client with `get_client_with_reconnect` (a pooled
revalidation, and on a cold worker a Vault read plus a TLS handshake) and then talk to the daemon,
all on the loop thread. Against a cluster that accepts TCP and then goes silent, each call parked
the whole worker for its socket timeout: no other request, health probe included, was served.

The fakes below block the way a slow daemon does (`time.sleep`, in the calling thread) on every
connect and every daemon call. The real routers run on the real event loop through an ASGI
transport while a ticker measures how long the loop goes without running it. A handler that keeps
its blocking work off the loop leaves the ticker on time; one that does not shows a gap at least as
long as one blocking call.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable, Dict, List, Tuple

import httpx
import pytest
from fastapi import FastAPI

from tests import _lxd_detail_fakes as fakes
from tests._lxd_detail_fakes import (
    HOST,
    SlowService,
    app,
    instances_router,
    networks_router,
    profiles_router,
    storage_pools_router,
)

# How long one blocking call holds its thread. Far above scheduler noise, short enough that the
# eleven cases stay quick.
SLOW = 0.4
# The loop may miss a tick by this much without the handler being at fault.
GAP_ALLOWED = 0.2


async def _max_loop_gap(app: FastAPI, method: str, path: str, **kwargs) -> Tuple[int, float]:
    """Drive one request while a ticker records the longest stretch the loop went unserved."""
    done = asyncio.Event()
    worst = 0.0

    async def ticker() -> None:
        nonlocal worst
        while not done.is_set():
            started = time.monotonic()
            await asyncio.sleep(0.01)
            worst = max(worst, time.monotonic() - started - 0.01)

    tick = asyncio.create_task(ticker())
    await asyncio.sleep(0.02)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.request(method, path, **kwargs)
    finally:
        done.set()
        await tick
    return response.status_code, worst


ROUTES: List[Tuple[str, Callable, str, str, Dict[str, Any]]] = [
    ("get_network", networks_router, "GET", "/networks/lxdbr0", {"params": {"host": HOST}}),
    ("get_network_state", networks_router, "GET", "/networks/lxdbr0/state", {"params": {"host": HOST}}),
    ("delete_network", networks_router, "DELETE", "/networks/qa-net", {"params": {"host": HOST}}),
    ("get_profile", profiles_router, "GET", "/profiles/qa-profile", {"params": {"host": HOST}}),
    ("delete_profile", profiles_router, "DELETE", "/profiles/qa-profile", {"params": {"host": HOST}}),
    ("get_storage_pool", storage_pools_router, "GET", "/storage/pools/qa-pool", {"params": {"host": HOST}}),
    (
        "get_storage_pool_resources",
        storage_pools_router,
        "GET",
        "/storage/pools/qa-pool/resources",
        {"params": {"host": HOST}},
    ),
    (
        "create_storage_pool",
        storage_pools_router,
        "POST",
        "/storage/pools",
        {"params": {"host": HOST}, "json": {"name": "qa-pool", "driver": "dir", "config": {}}},
    ),
    (
        "update_storage_pool",
        storage_pools_router,
        "PUT",
        "/storage/pools/qa-pool",
        {"params": {"host": HOST}, "json": {"description": "qa"}},
    ),
    ("delete_storage_pool", storage_pools_router, "DELETE", "/storage/pools/qa-pool", {"params": {"host": HOST}}),
    (
        "set_instance_nic_address",
        instances_router,
        "PATCH",
        "/instances/qa-vm/devices/eth0/address",
        {"json": {"host": HOST, "project": "default", "ipv4_address": "10.0.0.20"}},
    ),
]


@pytest.mark.parametrize("name,router,method,path,kwargs", ROUTES, ids=[r[0] for r in ROUTES])
async def test_a_slow_cluster_leaves_the_loop_free(monkeypatch, name, router, method, path, kwargs):
    monkeypatch.setattr(fakes, "DELAY", SLOW)
    module = router(monkeypatch)
    mounted = app(monkeypatch, module, SlowService())

    status, gap = await _max_loop_gap(mounted, method, path, **kwargs)

    assert status == 200, f"{name} did not complete against the slow fake: {status}"
    assert gap < GAP_ALLOWED, (
        f"{name} held the event loop for {gap:.2f}s; a blocking connect or daemon call runs on "
        "the loop thread"
    )
