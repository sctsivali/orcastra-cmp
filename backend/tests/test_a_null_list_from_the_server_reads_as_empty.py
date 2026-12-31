"""A server may answer `null` for a list or a map that has nothing in it.

Incus does it for the profiles of an instance that has none. Read as is, one such value fails
the whole record: the instance leaves the list, or the page answers 500.
"""

import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app.routers import lxd_server, network_acls  # noqa: E402
from app.services import console_service, monitoring_sweep  # noqa: E402
from app.services.lxd import gpu_model  # noqa: E402
from app.services.lxd.instance import _vm_info_from_row  # noqa: E402
from app.services.lxd.utils import InstanceWrapper, display_addresses  # noqa: E402

BARE = {
    "name": "app-01", "status": "Running", "status_code": 103, "type": "container", "project": "cust-a",
    "architecture": "x86_64", "config": None, "devices": None, "profiles": None,
    "expanded_config": None, "expanded_devices": None, "state": None,
}


class _Reply:
    status_code = 200

    def __init__(self, metadata):
        self._metadata = metadata
        self.headers = {}

    def json(self):
        return {"metadata": self._metadata}


class _Node:
    """An API path that answers every GET with one body and keeps what is written to it."""

    def __init__(self, metadata, sent=None):
        self.metadata, self.sent = metadata, sent if sent is not None else []

    def __getitem__(self, _name):
        return self

    def get(self, **_kwargs):
        return _Reply(self.metadata)

    def patch(self, **kwargs):
        self.sent.append(kwargs["json"])


def test_an_instance_without_a_profile_stays_in_the_list() -> None:
    vm = _vm_info_from_row(dict(BARE), "c1", "https://192.0.2.10:8443")
    assert (vm.name, vm.profiles, vm.devices, vm.config) == ("app-01", [], {}, {})


def test_the_single_instance_read_holds_lists_and_maps_not_null() -> None:
    wrapped = InstanceWrapper(dict(BARE), SimpleNamespace(), "cust-a")
    assert (wrapped.config, wrapped.devices, wrapped.profiles) == ({}, {}, [])


def test_an_interface_without_addresses_does_not_hide_the_others() -> None:
    network = {
        "eth0": {"addresses": None},
        "eth1": {"addresses": [{"family": "inet", "address": "192.0.2.7", "scope": "global"}]},
    }
    assert display_addresses(network) == ["192.0.2.7"]


def test_an_acl_without_rules_is_listed(monkeypatch) -> None:
    row = {"name": "empty", "project": "cust-a", "ingress": None, "egress": None, "config": None, "used_by": None}
    service = SimpleNamespace(connection_manager=SimpleNamespace(get_client=lambda _node: SimpleNamespace()))
    monkeypatch.setattr(network_acls, "list_across_projects", lambda *_args, **_kwargs: ([row], True))
    read = network_acls._fetch_acls_for_node(service, "c1", None)
    assert [(acl.name, acl.ingress, acl.egress, acl.config, acl.used_by) for acl in read.rows] == [
        ("empty", [], [], {}, [])
    ]


def test_a_cluster_without_warnings_does_not_end_the_sweep() -> None:
    client = SimpleNamespace(api=SimpleNamespace(warnings=_Node(None)))
    service = SimpleNamespace(get_client_with_reconnect=lambda _name: client)
    assert monitoring_sweep._node_warnings(service, "c1") == []


def _console(monkeypatch, client) -> console_service.ConsoleService:
    service = console_service.ConsoleService.__new__(console_service.ConsoleService)
    lxd = SimpleNamespace(ensure_connection=lambda _host: True, get_client_with_reconnect=lambda _host: client)
    monkeypatch.setattr(console_service.ConsoleService, "lxd_service", lxd, raising=False)
    return service


@pytest.mark.parametrize("project", ["default", "cust-a"])
def test_the_startup_order_of_a_bare_instance_can_be_set(monkeypatch, project) -> None:
    saved = []
    model = SimpleNamespace(config=None, devices=None, profiles=None)
    model.save = lambda wait: saved.append({"config": model.config})
    node = _Node(dict(BARE), saved)
    client = SimpleNamespace(
        api=SimpleNamespace(instances=node), instances=SimpleNamespace(get=lambda _name: model),
    )
    done, problem = _console(monkeypatch, client).update_startup_order(
        "c1", project, [{"instance_name": "app-01", "priority": 5}]
    )
    assert (done, problem) == (True, None)
    assert saved == [{"config": {"boot.autostart.priority": "5"}}]


def test_the_startup_order_lists_a_bare_instance(monkeypatch) -> None:
    client = SimpleNamespace(api=SimpleNamespace(instances=_Node([dict(BARE)])))
    entries, problem = _console(monkeypatch, client).get_startup_order("c1", "cust-a")
    assert problem is None
    assert [entry.instance_name for entry in entries] == ["app-01"]


@pytest.mark.parametrize("project", ["default", "cust-a"])
def test_a_bare_instance_has_no_iso_attached(monkeypatch, project) -> None:
    model = SimpleNamespace(devices=None)
    client = SimpleNamespace(
        api=SimpleNamespace(instances=_Node(dict(BARE))), instances=SimpleNamespace(get=lambda _name: model),
    )
    assert _console(monkeypatch, client).get_instance_iso("app-01", "c1", project) == (None, None)


@pytest.mark.asyncio
async def test_a_server_that_hides_its_configuration_still_answers(monkeypatch) -> None:
    # A restricted certificate reads `config: null`.
    client = SimpleNamespace(host_info={
        "config": None, "environment": None, "api_extensions": None, "api_version": "1.0", "auth": "trusted",
    })
    monkeypatch.setattr(lxd_server, "verify_cluster_access", lambda _name: None)
    monkeypatch.setattr(lxd_server, "connect_or_get_client", lambda _service, _name: client)
    monkeypatch.setattr(lxd_server, "get_node_metadata_store", lambda: SimpleNamespace(get_all_node_metadata=dict))
    info = await lxd_server.get_server_info("c1", SimpleNamespace())
    assert (info.node, info.config, info.environment) == ("c1", {}, {})
    assert await lxd_server.get_server_config("c1", SimpleNamespace()) == {}


def test_a_gpu_profile_without_devices_is_listed() -> None:
    card = {
        "driver": "nvidia", "vendor_id": "10de", "product": "GPU", "pci_address": "0000:01:00.0",
        "mdev": {"nvidia-1": {"available": 1, "devices": None}},
    }
    cards = gpu_model.parse_gpu_cards([card])
    assert cards[0].mdev_profiles[0].devices == []
