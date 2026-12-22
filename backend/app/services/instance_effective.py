"""What an instance runs with once its profiles are applied: the "what is this machine" facts.

Built from the instance record a list or detail read already holds, so it costs no cluster call.
A fact the record does not carry stays null; it is never replaced by a default the reader could
mistake for the instance's own setting.
"""

from typing import Any, Dict, List, Mapping, Optional

from app.models.schemas import (
    InstanceEffective,
    InstanceInterface,
    InstanceLimitSpecification,
    InstanceRootDiskSpecification,
    VMInfo,
)
from app.services.lxd.utils import is_display_address


def limit_specification(
    vm: VMInfo,
    config_key: str,
    effective_value: Optional[str],
) -> InstanceLimitSpecification:
    configured = (vm.config or {}).get(config_key) if isinstance(vm.config, dict) else None
    if configured not in (None, ""):
        return InstanceLimitSpecification(value=str(configured), source="explicit")
    if vm.effective_limits_known:
        if effective_value not in (None, ""):
            return InstanceLimitSpecification(value=str(effective_value), source="inherited")
        # LXD VMs have daemon defaults even when neither the instance nor a profile names a
        # limit. Containers do not. Keep that provenance distinct from both "unlimited" and
        # an inherited value so the UI does not invent host capacity or misstate the purchase.
        if vm.type == "virtual-machine":
            defaults = {"limits.cpu": "1", "limits.memory": "1GiB"}
            if config_key in defaults:
                return InstanceLimitSpecification(
                    value=defaults[config_key], source="default"
                )
        return InstanceLimitSpecification(value=None, source="unlimited")
    return InstanceLimitSpecification(value=None, source="unknown")


def _root_device(devices: Optional[dict]) -> Optional[dict]:
    if not isinstance(devices, dict):
        return None
    for device in devices.values():
        if not isinstance(device, dict) or device.get("type") != "disk":
            continue
        # Device names are operator-controlled. A data disk can legitimately be named "root";
        # only the mount path identifies the instance root disk.
        if device.get("path") == "/":
            return device
    return None


def root_disk_specification(vm: VMInfo) -> InstanceRootDiskSpecification:
    explicit = _root_device(vm.devices)
    effective = _root_device(vm.expanded_devices)
    pool = (effective or explicit or {}).get("pool")
    explicit_size = (explicit or {}).get("size")
    effective_size = (effective or {}).get("size")
    if explicit_size not in (None, ""):
        return InstanceRootDiskSpecification(
            value=str(explicit_size), pool=pool, source="explicit"
        )
    if effective_size not in (None, ""):
        return InstanceRootDiskSpecification(
            value=str(effective_size), pool=pool, source="inherited"
        )
    if vm.expanded_devices_known and effective is not None:
        return InstanceRootDiskSpecification(value=None, pool=pool, source="pool_default")
    return InstanceRootDiskSpecification(value=None, pool=pool, source="unknown")


def gpu_devices(vm: VMInfo) -> List[str]:
    expanded = vm.expanded_devices if isinstance(vm.expanded_devices, dict) else {}
    return sorted(
        name for name, device in expanded.items() if isinstance(device, dict) and device.get("type") == "gpu"
    )


def _flag(config: Mapping[str, Any], key: str) -> Optional[bool]:
    """An LXD boolean, or None when the key is unset. LXD accepts true, 1, yes and on."""
    value = str(config.get(key) or "").strip().lower()
    return value in ("true", "1", "yes", "on") if value else None


def _addresses(state: Optional[Mapping[str, Any]], mac: Optional[str]) -> Optional[List[Dict[str, Any]]]:
    """The addresses on one NIC, or None when the record does not say."""
    # The guest names its own interfaces, so an interface is matched to its device by MAC alone.
    network = state.get("network") if isinstance(state, Mapping) else None
    if not mac or not isinstance(network, Mapping):
        return None
    matched = [
        data for data in network.values()
        if isinstance(data, Mapping) and str(data.get("hwaddr") or "").lower() == mac.lower()
    ]
    if not matched:
        return None
    return [a for data in matched for a in data.get("addresses") or [] if is_display_address(a)]


def _family(addresses: Optional[List[Dict[str, Any]]], family: str) -> Optional[List[str]]:
    return None if addresses is None else [a["address"] for a in addresses if a.get("family") == family]


def _interfaces(vm: VMInfo, state: Optional[Mapping[str, Any]]) -> List[InstanceInterface]:
    config = vm.config or {}
    interfaces = []
    for name, device in sorted((vm.expanded_devices or {}).items()):
        if not isinstance(device, dict) or device.get("type") != "nic":
            continue
        mac = device.get("hwaddr") or config.get(f"volatile.{name}.hwaddr") or None
        addresses = _addresses(state, mac)
        interfaces.append(
            InstanceInterface(
                name=name,
                network=device.get("network") or None,
                parent=device.get("parent") or None,
                mac=mac,
                ipv4=_family(addresses, "inet"),
                ipv6=_family(addresses, "inet6"),
                # LXD also accepts "none", which turns addressing off rather than pinning one.
                fixed_ipv4=_fixed(device.get("ipv4.address")),
                fixed_ipv6=_fixed(device.get("ipv6.address")),
            )
        )
    return interfaces


def _fixed(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if text and text.lower() != "none" else None


def effective_of(
    vm: VMInfo,
    *,
    expanded_config: Any,
    state: Optional[Mapping[str, Any]] = None,
) -> InstanceEffective:
    known = isinstance(expanded_config, Mapping)
    config: Mapping[str, Any] = expanded_config if known else {}
    virtual_machine = vm.type == "virtual-machine"
    gpus = gpu_devices(vm)

    def with_default(key: str, default: bool) -> Optional[bool]:
        if not known:
            return None
        value = _flag(config, key)
        return default if value is None else value

    return InstanceEffective(
        cpu=limit_specification(vm, "limits.cpu", vm.effective_cpu_limit),
        memory=limit_specification(vm, "limits.memory", vm.effective_memory_limit),
        root_disk=root_disk_specification(vm),
        gpu_count=len(gpus) if vm.expanded_devices_known else None,
        gpu_devices=gpus,
        # Unset is its own answer: LXD then restores the state the instance had before the reboot.
        autostart=("unset" if _flag(config, "boot.autostart") is None else
                   "on" if _flag(config, "boot.autostart") else "off") if known else None,
        secure_boot=with_default("security.secureboot", True) if virtual_machine else None,
        nesting=None if virtual_machine else with_default("security.nesting", False),
        privileged=None if virtual_machine else with_default("security.privileged", False),
        interfaces=_interfaces(vm, state) if vm.expanded_devices_known else None,
    )
