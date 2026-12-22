"""A write whose LXD operation outlives the wait is answered 504, never as a refusal.

LXD goes on applying the change after the dashboard stops waiting. Answered as a 400 or 500 it
reads as "nothing happened", and the operator repeats a write that then lands twice.
"""

from types import SimpleNamespace
from typing import Any

import pytest

from app.core.lxd_errors import OperationStillRunning, audit_error_code, cluster_call_error, lxd_http_error
from app.routers import network_acls, networks, profiles, storage_pools
from app.services.lxd import utils


class _Running:
    status_code = 200

    def json(self) -> Any:
        return {"type": "sync", "operation": "/1.0/operations/op-1", "metadata": {"id": "op-1", "status": "Running"}}


def _client() -> Any:
    operation = SimpleNamespace(
        get=lambda **_k: _Running(), wait=SimpleNamespace(get=lambda **_k: _Running())
    )
    return SimpleNamespace(api=SimpleNamespace(operations={"op-1": operation}))


def _still_running() -> OperationStillRunning:
    with pytest.raises(OperationStillRunning) as caught:
        utils.wait_for_lxd_operation(_client(), _Running(), timeout=1)
    return caught.value


def test_every_mapping_answers_504(monkeypatch) -> None:
    cleared = []
    monkeypatch.setattr(networks, "_invalidate_network_lists", lambda: cleared.append("networks"))
    monkeypatch.setattr(storage_pools, "_invalidate_pool_lists", lambda: cleared.append("pools"))
    monkeypatch.setattr(
        profiles, "get_cache_manager", lambda: SimpleNamespace(invalidate_resource_cache=cleared.append)
    )
    exc = _still_running()
    answers = [
        lxd_http_error(exc, "Image", "qa"),
        cluster_call_error(network_acls.logger, exc, host="qa", action="updating it", noun="Thing", name="qa"),
        network_acls._acl_failure(exc, "qa", "updating the network ACL", "qa"),
        networks._lxd_http_error(exc, "qa"),
        storage_pools._pool_write_error(exc, "qa", "qa"),
        profiles._refusal(exc, "qa"),
    ]
    assert [answer.status_code for answer in answers] == [504] * 6
    assert all("still working" in answer.detail for answer in answers)
    assert cleared == ["networks", "pools", "profiles"], "a list must not keep the state from before the change"
    assert audit_error_code(exc) == "LXD_TIMEOUT"
