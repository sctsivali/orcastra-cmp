"""Host-level detail is for Partners and Admins; a Tenant gets the same body without it.

A Tenant reaches its instances, never the hypervisor: the LXD endpoint, the cluster member, the
host process id, storage pool paths and the host side of config and devices (host paths and
bridges, raw.*, idmap). /nodes withholds the endpoint the same way (routers/nodes.py
`_availability_for_user`).

important: never mutate the input; a Tenant gets a copy. With Redis down the cache manager hands
back the stored object itself, so redacting in place would strip the next Partner's response too.

The tier comes from `caller_tier()`, which reads the org-scope context. A route must run under
`org_scope_dependency`, or an unset scope reads as Admin; a ratchet test pins that.
"""

import re
from typing import Any, Mapping, Optional, TypeVar

from pydantic import BaseModel

from app.core.org_scope import current_view_only_clusters
from app.core.task_scope import Tier
from app.core.tenant_visibility import (
    filter_visible_lxd_references,
    parse_lxd_reference,
    without_member_target,
)

HOST_DETAIL_TIERS = frozenset({"admin", "partner"})
# Instance and profile config a Tenant may read: limits, the image's identity, boot and snapshot
# settings, the base image and the instance's own MAC addresses. raw.*, idmap and other volatile
# state describe the host; cloud-init, user.* and environment can carry another party's secrets.
# image.* is free-form like user.*, so only the properties an image carries pass, never the prefix;
# limits., boot. and snapshots. are keys LXD validates.
TENANT_CONFIG_PREFIXES = ("limits.", "boot.", "snapshots.")
TENANT_CONFIG_KEYS = frozenset({
    "security.secureboot", "volatile.base_image",
    "image.architecture", "image.description", "image.label", "image.os", "image.release",
    "image.serial", "image.type", "image.variant", "image.version",
})
_INSTANCE_MAC = re.compile(r"volatile\.[^.]+\.hwaddr")
# Device fields a Tenant may read, by device type; any other type keeps only its type. A device keeps
# its name either way, since the UI tells an instance's own devices from inherited ones by name.
TENANT_DEVICE_FIELDS = {
    "disk": frozenset({"type", "path", "pool", "size", "size.state", "boot.priority", "readonly"}),
    "nic": frozenset({
        "type", "name", "network", "nictype", "hwaddr", "ipv4.address", "ipv6.address", "boot.priority",
    }),
}
_TYPE_ONLY = frozenset({"type"})

Model = TypeVar("Model", bound=BaseModel)


def sees_host_detail(tier: Tier) -> bool:
    return tier in HOST_DETAIL_TIERS


def _without(model: Model, tier: Tier, **update: Any) -> Model:
    return model if sees_host_detail(tier) else model.model_copy(update=update)


def tenant_config(config: Mapping[str, Any]) -> dict:
    return {
        key: value for key, value in config.items()
        if key in TENANT_CONFIG_KEYS or key.startswith(TENANT_CONFIG_PREFIXES) or _INSTANCE_MAC.fullmatch(key)
    }


def tenant_device(device: Mapping[str, Any]) -> dict:
    kind = device.get("type")
    kept = {key: value for key, value in device.items() if key in TENANT_DEVICE_FIELDS.get(kind, _TYPE_ONLY)}
    # A disk's source names a volume when the disk sits on a pool, and a host path otherwise; an
    # absolute source is dropped even beside a pool, whatever LXD would make of it.
    source = device.get("source")
    if kind == "disk" and device.get("pool") and isinstance(source, str) and not source.startswith("/"):
        kept["source"] = source
    return kept


def tenant_devices(devices: Optional[Mapping[str, Mapping[str, Any]]]) -> Optional[dict]:
    if devices is None:
        return None
    return {name: tenant_device(device or {}) for name, device in devices.items()}


def tenant_effective(effective: Optional[Model]) -> Optional[Model]:
    """The expanded specification without what describes the host: how a container is confined and
    which host interface a NIC sits on."""
    if effective is None:
        return None
    interfaces = getattr(effective, "interfaces")
    return effective.model_copy(update={
        "nesting": None,
        "privileged": None,
        "interfaces": None if interfaces is None else [
            interface.model_copy(update={"parent": None}) for interface in interfaces
        ],
    })


def _viewed(cluster_id: Optional[str]) -> bool:
    return bool(cluster_id) and cluster_id in current_view_only_clusters()


def needs_row_cut(tier: Tier) -> bool:
    """Whether a list has to be cut row by row for this caller.

    important: someone who may only look at a cluster keeps the host's side of it, and loses from
    every `config` block what a Tenant loses. LXD keeps storage credentials, BGP passwords and
    free-form user.* keys in those blocks, and any of them could open a way to change the cluster.
    """
    return not sees_host_detail(tier) or bool(current_view_only_clusters())


def _with_config(model: Model, config: Mapping[str, Any]) -> Model:
    """The same object on a cluster the caller runs, and with this config on one they only view."""
    return model.model_copy(update={"config": config}) if _viewed(getattr(model, "node", None)) else model


def _viewed_devices(devices: Optional[Mapping[str, Mapping[str, Any]]]) -> Optional[dict]:
    """Devices without their free-form keys, which a note or a token can sit in."""
    if devices is None:
        return None
    return {
        name: {key: value for key, value in (device or {}).items() if not key.startswith("user.")}
        for name, device in devices.items()
    }


def _allowed(config: Optional[Mapping[str, Any]], keys: frozenset, prefixes: tuple = ()) -> dict:
    return {key: value for key, value in (config or {}).items() if key in keys or key.startswith(prefixes)}


def vm_for_tier(vm: Model, tier: Tier) -> Model:
    """An instance row for a Tenant: no LXD endpoint, no cluster member, and config and devices
    cut to what describes the instance rather than its host.

    Someone who may only look at the cluster keeps the host's side and loses the config a Tenant
    loses: cloud-init and environment can hold a password that would let them change the guest.
    """
    config = getattr(vm, "config", None)
    if sees_host_detail(tier):
        if not _viewed(getattr(vm, "host", None)):
            return vm
        return vm.model_copy(update={
            "config": None if config is None else tenant_config(config),
            "devices": _viewed_devices(getattr(vm, "devices", None)),
            "expanded_devices": _viewed_devices(getattr(vm, "expanded_devices", None)),
        })
    return vm.model_copy(update={
        "host_endpoint": None,
        "location": None,
        "config": None if config is None else tenant_config(config),
        "devices": tenant_devices(getattr(vm, "devices", None)),
        "expanded_devices": tenant_devices(getattr(vm, "expanded_devices", None)),
        "effective": tenant_effective(getattr(vm, "effective", None)),
    })


def vm_list_for_tier(response: Model, tier: Tier) -> Model:
    if not needs_row_cut(tier):
        return response
    rows = [vm_for_tier(vm, tier) for vm in getattr(response, "vms")]
    return response.model_copy(update={"vms": rows})


def metrics_for_tier(metrics: Model, tier: Tier) -> Model:
    """An instance's live sample: no host process id or root pool driver for a Tenant."""
    return _without(metrics, tier, pid=None, disk_io_storage_driver=None)


def cluster_for_tier(cluster: Model, tier: Tier) -> Model:
    """A registered cluster as a Tenant may read it: its name, status and place.

    The endpoint, the hypervisor family, whether it is clustered, the certificate's name and the
    raw status error all describe the hypervisor; the error can carry the endpoint itself.
    """
    return _without(
        cluster,
        tier,
        endpoint=None,
        cluster_type=None,
        clustered=None,
        certificate_common_name=None,
        error_message=None,
        merchant_id=None,
    )


def cluster_list_for_tier(response: Model, tier: Tier) -> Model:
    if sees_host_detail(tier):
        return response
    rows = [cluster_for_tier(cluster, tier) for cluster in getattr(response, "clusters")]
    return response.model_copy(update={"clusters": rows})


def _tenant_used_by(model: Model) -> list:
    # Only references to an instance or its root volume, which the route already narrowed to the
    # Tenant's ACL. Any other reference passes on any rule in its project, so it would name other
    # parties' custom volumes and images.
    return [
        without_member_target(reference)
        for reference in (str(ref) for ref in getattr(model, "used_by", None) or [])
        if parse_lxd_reference(reference)[1] is not None
    ]


def pool_for_tier(pool: Model, tier: Tier) -> Model:
    """A storage pool as a Tenant may read it: its name and what uses it.

    A pool is shared by every party on the cluster, so its config (size, source, remote names),
    driver and state describe the provider's storage. The capacity routes refuse a Tenant for the
    same reason.
    """
    if sees_host_detail(tier):
        return _with_config(pool, {})
    # The description is the operator's note about the pool and often names its backend.
    return pool.model_copy(update={
        "config": {}, "driver": None, "status": None, "description": "",
        "used_by": _tenant_used_by(pool),
    })


# Volume config a Tenant may read: the size and the snapshot settings it can act on. Every other
# key names the pool's backend (zfs.*, block.*, lvm.*) or volatile host state.
TENANT_VOLUME_CONFIG_KEYS = frozenset({"size"})
TENANT_VOLUME_CONFIG_PREFIXES = ("snapshots.",)


def volume_for_tier(volume: Model, tier: Tier) -> Model:
    """A storage volume as a Tenant may read it.

    Its size and snapshot settings stay; `location` is the cluster member that holds it, which
    `vm_for_tier` already withholds for an instance.
    """
    config = _allowed(getattr(volume, "config"), TENANT_VOLUME_CONFIG_KEYS, TENANT_VOLUME_CONFIG_PREFIXES)
    if sees_host_detail(tier):
        return _with_config(volume, config)
    return volume.model_copy(update={
        "config": config,
        "location": None,
        # A Partner creates volumes, so the description is the operator's note.
        "description": "",
        "used_by": _tenant_used_by(volume),
    })


def volume_list_for_tier(response: Model, tier: Tier) -> Model:
    if not needs_row_cut(tier):
        return response
    rows = [volume_for_tier(volume, tier) for volume in getattr(response, "volumes")]
    return response.model_copy(update={"volumes": rows})


def pool_list_for_tier(response: Model, tier: Tier) -> Model:
    if not needs_row_cut(tier):
        return response
    rows = [pool_for_tier(pool, tier) for pool in getattr(response, "pools")]
    return response.model_copy(update={"pools": rows})


def profile_for_tier(profile: Model, tier: Tier) -> Model:
    """A profile for a Tenant: the same config and device allowlist as an instance. On a cluster the
    caller may only look at, the config is cut the same way."""
    config = tenant_config(getattr(profile, "config") or {})
    if sees_host_detail(tier):
        if not _viewed(getattr(profile, "node", None)):
            return profile
        return profile.model_copy(update={
            "config": config, "devices": _viewed_devices(getattr(profile, "devices", None)),
        })
    return profile.model_copy(update={
        "config": config,
        "devices": tenant_devices(getattr(profile, "devices") or {}),
        # The provider's note, as on a project, a pool, a volume and a network.
        "description": "",
    })


def profile_list_for_tier(response: Model, tier: Tier) -> Model:
    if not needs_row_cut(tier):
        return response
    rows = [profile_for_tier(profile, tier) for profile in getattr(response, "profiles")]
    return response.model_copy(update={"profiles": rows})


def project_for_tier(project: Model, host: str, tier: Tier) -> Model:
    """A project as a Tenant may read it: its limits and its own instances.

    A project's used_by is LXD's whole inventory of it (every party's instances, profiles, images
    and volumes), and its features.*, user.* and restricted.* config is the provider's. The project
    card reads limits.* only (`components/dashboard/project-card.tsx`). used_by goes through the
    request's tenant filter, so this runs on the request path, never inside a shared cache build.
    """
    config = getattr(project, "config") or {}
    if sees_host_detail(tier):
        if not _viewed(host):
            return project
        return project.model_copy(update={
            "config": {key: value for key, value in config.items() if not key.startswith("user.")},
        })
    return project.model_copy(update={
        "config": {key: value for key, value in config.items() if key.startswith("limits.")},
        "used_by": filter_visible_lxd_references(host, list(getattr(project, "used_by") or [])),
        # The provider's note and its user.tags (services/lxd/projects.py) describe the project from
        # the provider's side, as a pool's or a volume's description does.
        "description": "",
        "tags": [],
    })


# Network config a Tenant may read: what its own instance sees from the inside (the gateway
# addresses, NAT, DHCP, DNS, MTU and the ACLs applied to its traffic). Every other key describes
# the host side: bridge.external_interfaces and parent name host interfaces, tunnel.* and bgp.*
# name remote peers and may carry a password, ovn.* the chassis, raw.* and user.* are free-form.
TENANT_NETWORK_CONFIG_KEYS = frozenset({
    "ipv4.address", "ipv4.nat", "ipv4.dhcp", "ipv6.address", "ipv6.nat", "ipv6.dhcp",
    "ipv6.dhcp.stateful", "dns.domain", "dns.mode", "bridge.mtu", "mtu", "security.acls",
})
# Network state a Tenant may read; bridge, bond, vlan and ovn name host devices and members.
TENANT_NETWORK_STATE_KEYS = ("addresses", "counters", "mtu", "state", "type")


def network_for_tier(network: Model, tier: Tier) -> Model:
    """A network as a Tenant may read it."""
    config = _allowed(getattr(network, "config"), TENANT_NETWORK_CONFIG_KEYS)
    if sees_host_detail(tier):
        return _with_config(network, config)
    return network.model_copy(update={
        "config": config,
        # The description is the operator's note about the network and often names its uplink.
        "description": "",
    })


def acl_for_tier(acl: Model, tier: Tier) -> Model:
    """A network ACL as a Tenant may read it: the rules, which decide its own instance's traffic.
    The descriptions, each rule's included, and the free-form config are the provider's notes."""
    if sees_host_detail(tier):
        return _with_config(acl, {})
    return acl.model_copy(update={
        "description": "",
        "config": {},
        **{
            direction: [
                {key: value for key, value in rule.items() if key != "description"}
                for rule in getattr(acl, direction) or []
            ]
            for direction in ("ingress", "egress")
        },
    })


def network_state_for_tier(state: Mapping[str, Any], tier: Tier) -> Mapping[str, Any]:
    if sees_host_detail(tier):
        return state
    return {key: state[key] for key in TENANT_NETWORK_STATE_KEYS if key in state}


# What a Tenant keeps of one cluster on the monitoring dashboard: whether it answers and how many
# of the Tenant's own instances run there. Host load counts every other party's instances too, so
# a Tenant monitors its instances and the clusters' status only.
TENANT_CLUSTER_MONITORING_FIELDS = frozenset({
    "node_name", "is_online", "cluster_status", "collection_timed_out", "cpu_reporting_instances",
    "instance_count", "running_instances", "container_count", "vm_count",
})

# Fleet figures the dashboard derives from the hosts' capacity and load.
FLEET_HOST_FIGURES = (
    "total_cpu", "used_cpu", "cpu_usage_percent", "realtime_cpu_percent", "cpu_busy_threads",
    "cpu_busy_percent", "cpu_reporting_threads", "total_memory_bytes", "used_memory_bytes",
    "memory_usage_percent", "realtime_memory_bytes", "realtime_memory_percent",
    "total_storage_bytes", "used_storage_bytes", "storage_usage_percent", "total_gpu",
    "total_gpu_cards", "total_gpu_display_cards", "total_gpu_integrated_cards", "used_gpu",
)


def cluster_monitoring_for_tenant(node: Model) -> Model:
    """One cluster's monitoring row for a Tenant, with every host figure set to null."""
    update: dict = {
        field: None for field in type(node).model_fields if field not in TENANT_CLUSTER_MONITORING_FIELDS
    }
    update.update(cpu_status="unavailable", gpu_models=[])
    return node.model_copy(update=update)


def monitoring_dashboard_for_tier(response: Model, tier: Tier) -> Model:
    """The monitoring dashboard as this tier may read it.

    A Tenant keeps cluster counts and status, its own instance counts and its own instances'
    usage; the hosts' capacity and load, storage pools, cluster warnings and the raw status error
    are withheld. Null rather than 0, so a client cannot read an idle or empty fleet into them.
    """
    if sees_host_detail(tier):
        return response
    update: dict = dict.fromkeys(FLEET_HOST_FIGURES)
    update.update(
        cpu_status="unavailable",
        storage_pools=[],
        warnings=None,
        nodes=[cluster_monitoring_for_tenant(node) for node in getattr(response, "nodes")],
    )
    return response.model_copy(update=update)
