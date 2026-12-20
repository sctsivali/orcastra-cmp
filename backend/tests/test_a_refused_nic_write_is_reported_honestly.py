"""A NIC address write the cluster refused is reported like every other converted route.

LXD can refuse a device write after it has stored the device: on nuc1 an instance whose ZFS dataset
was gone saved the new address and then failed "writing backup file". The route answered 400 but
left the instance cache as it was, so the console kept showing the old address. A refusal is also
an operational answer, not a fault in this service (WARNING, with the refusal's error code on the
activity row), and a connection that drops mid-write is an unreachable cluster (503), not a refusal.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

from fastapi.testclient import TestClient
from pylxd.exceptions import ClientConnectionFailed, LXDAPIException

from tests._lxd_detail_fakes import HOST, SlowService, app, instances_router


class _Refusal(LXDAPIException):
    def __init__(self, message: str) -> None:  # noqa: D107 - pylxd's needs a response
        Exception.__init__(self, message)
        self.response = SimpleNamespace(status_code=500, json=lambda: {"error": message})

    def __str__(self) -> str:
        return self.args[0]


BACKUP_FAILURE = (
    "Failed writing backup file: Failed running: zfs set mountpoint=legacy canmount=noauto "
    "pool/virtual-machines/qa-vm: exit status 1"
)


def _mounted(monkeypatch, failure: BaseException):
    module = instances_router(monkeypatch)

    def write(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(module, "set_nic_address_sync", write)
    return app(monkeypatch, module, SlowService())


def _patch(mounted):
    return TestClient(mounted, raise_server_exceptions=False).patch(
        "/instances/qa-vm/devices/eth0/address",
        json={"host": HOST, "project": "default", "ipv4_address": "10.0.0.20"},
    )


def _row(mounted):
    (row,) = [r for r in mounted.state.calls["activity"] if r["action"] == "instance.nic.address"]
    return row


def test_a_refused_write_clears_the_instance_cache_and_says_why(monkeypatch, caplog):
    mounted = _mounted(monkeypatch, _Refusal(BACKUP_FAILURE))

    with caplog.at_level(logging.WARNING, logger="app.routers.instances"):
        response = _patch(mounted)

    assert response.status_code == 400, response.text
    assert "refused the change" in response.json()["detail"]
    assert "instances" in mounted.state.calls["invalidated"], "the console would keep the old address"
    row = _row(mounted)
    assert row["result"] == "failure"
    assert row["error_code"] == "_Refusal"
    records = [r for r in caplog.records if "qa-vm" in r.getMessage()]
    assert records and all(r.levelno == logging.WARNING for r in records), [
        (r.levelname, r.getMessage()) for r in records
    ]


def test_a_connection_lost_mid_write_is_an_unreachable_cluster(monkeypatch, caplog):
    mounted = _mounted(monkeypatch, ClientConnectionFailed("connection reset by peer"))

    with caplog.at_level(logging.WARNING, logger="app.routers.instances"):
        response = _patch(mounted)

    assert response.status_code == 503, response.text
    assert "refused" not in response.json()["detail"]
    assert "instances" in mounted.state.calls["invalidated"]
    assert _row(mounted)["error_code"] == "UNREACHABLE"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
