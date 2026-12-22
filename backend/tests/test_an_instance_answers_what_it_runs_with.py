"""`VMInfo.effective`: the specification after profile expansion, from the record already read."""

import os

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
os.environ.setdefault("SECRET_KEY", "test-secret-key")

from app.core.host_detail import vm_for_tier  # noqa: E402
from app.services.lxd.instance import _vm_info_from_row  # noqa: E402

MAC = "00:16:3e:aa:bb:01"


def _row(**overrides):
    row = {
        "name": "web-01", "status": "Running", "status_code": 103, "type": "container", "project": "cust-a",
        "architecture": "x86_64", "config": {"volatile.eth0.hwaddr": MAC}, "devices": {},
        "expanded_config": {"limits.cpu": "0-3", "limits.memory": "4GiB", "security.nesting": "true"},
        "expanded_devices": {
            "root": {"type": "disk", "path": "/", "pool": "fast", "size": "40GiB"},
            "eth0": {"type": "nic", "network": "lxdbr0"},
            "eth1": {"type": "nic", "nictype": "bridged", "parent": "br-host", "hwaddr": "00:16:3E:AA:BB:02",
                     "ipv4.address": "10.0.0.9", "ipv6.address": "none"},
            "gpu0": {"type": "gpu"},
        },
        "state": {"network": {
            "lo": {"hwaddr": "", "addresses": [{"family": "inet", "address": "127.0.0.1", "scope": "local"}]},
            # The guest's own name for the interface differs from the device's.
            "enp5s0": {"hwaddr": MAC, "addresses": [
                {"family": "inet", "address": "10.0.0.5", "scope": "global"},
                {"family": "inet6", "address": "2001:db8::5", "scope": "global"},
                {"family": "inet6", "address": "fe80::1", "scope": "link"},
            ]},
            "docker0": {"hwaddr": "02:42:00:00:00:01", "addresses": [
                {"family": "inet", "address": "172.17.0.1", "scope": "global"}]},
        }},
    }
    row.update(overrides)
    return row


def _effective(**overrides):
    return _vm_info_from_row(_row(**overrides), "c1", "https://192.0.2.10:8443").effective


def test_profile_limits_reach_the_wire_with_their_source() -> None:
    effective = _effective()
    assert effective.cpu.model_dump() == {"value": "0-3", "source": "inherited"}
    assert effective.memory.model_dump() == {"value": "4GiB", "source": "inherited"}
    assert effective.root_disk.model_dump() == {"value": "40GiB", "pool": "fast", "source": "inherited"}
    assert (effective.gpu_count, effective.gpu_devices) == (1, ["gpu0"])


def test_each_interface_carries_its_own_addresses() -> None:
    eth0, eth1 = _effective().interfaces
    assert (eth0.name, eth0.network, eth0.mac) == ("eth0", "lxdbr0", MAC)
    assert (eth0.ipv4, eth0.ipv6, eth0.fixed_ipv4) == (["10.0.0.5"], ["2001:db8::5"], None)
    assert (eth1.parent, eth1.ipv4, eth1.fixed_ipv4, eth1.fixed_ipv6) == ("br-host", None, "10.0.0.9", None)


@pytest.mark.parametrize("state", [None, {}, {"network": None}])
def test_a_stopped_instance_keeps_its_interfaces_without_addresses(state) -> None:
    eth0, _ = _effective(state=state, status="Stopped").interfaces
    assert eth0.mac == MAC and eth0.ipv4 is None and eth0.ipv6 is None


def test_a_nic_read_without_an_address_says_none_rather_than_unread() -> None:
    eth0, _ = _effective(state={"network": {"eth0": {"hwaddr": MAC, "addresses": []}}}).interfaces
    assert (eth0.ipv4, eth0.ipv6) == ([], [])


def test_what_the_record_does_not_carry_is_null_and_never_a_default() -> None:
    row = _row()
    for key in ("expanded_config", "expanded_devices"):
        del row[key]
    effective = _vm_info_from_row(row, "c1", "https://192.0.2.10:8443").effective
    assert effective.cpu.source == effective.memory.source == effective.root_disk.source == "unknown"
    for field in ("gpu_count", "autostart", "nesting", "privileged", "interfaces"):
        assert getattr(effective, field) is None, field


@pytest.mark.parametrize("raw,answer", [("true", "on"), ("1", "on"), ("false", "off"), ("", "unset"), (None, "unset")])
def test_autostart_keeps_unset_apart_from_off(raw, answer) -> None:
    assert _effective(expanded_config={"boot.autostart": raw} if raw is not None else {}).autostart == answer


def test_each_kind_answers_only_its_own_security_settings() -> None:
    container = _effective(expanded_config={})
    assert (container.secure_boot, container.nesting, container.privileged) == (None, False, False)
    machine = _effective(type="virtual-machine", expanded_config={})
    assert (machine.secure_boot, machine.nesting, machine.privileged) == (True, None, None)
    assert _effective(type="virtual-machine", expanded_config={"security.secureboot": "false"}).secure_boot is False


def test_a_tenant_reads_its_specification_without_the_host_side() -> None:
    vm = _vm_info_from_row(_row(), "c1", "https://192.0.2.10:8443")
    tenant = vm_for_tier(vm, "tenant").effective
    assert tenant.cpu.value == "0-3" and tenant.root_disk.pool == "fast"
    assert tenant.nesting is None and tenant.privileged is None
    assert [i.parent for i in tenant.interfaces] == [None, None]
    assert "br-host" not in tenant.model_dump_json()
    # The shared record is not changed by the cut.
    assert vm.effective.interfaces[1].parent == "br-host" and vm.effective.nesting is True
    assert vm_for_tier(vm, "partner").effective.interfaces[1].parent == "br-host"


def test_a_cached_list_keeps_it() -> None:
    from app.models.schemas import VMInfo

    vm = _vm_info_from_row(_row(), "c1", "https://192.0.2.10:8443")
    assert VMInfo(**vm.model_dump(mode="json")).effective == vm.effective
    # An answer cached by an older build has no such field.
    old = vm.model_dump(mode="json")
    del old["effective"]
    assert VMInfo(**old).effective is None
