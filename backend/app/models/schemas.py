"""
Pydantic request and response models for the Orcastra API.
"""

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator
from typing import Optional, Dict, Any, List, Literal
from enum import Enum
from datetime import datetime, timezone
import re
from urllib.parse import urlparse

from app.core.cluster_endpoints import typed_endpoint_risk
from app.core.url_safety import normalize_endpoint
from app.core.lxd_names import LXD_NAME_PATTERN, POLICY_CONFIG_KEYS
# ClusterStatus lives in cluster_status.py beside derive_status, the only function that may
# produce it. Re-exported here for imports from this module.
from app.models.cluster_status import (  # noqa: F401
    AvailabilityReason,
    ClusterStatus,
    derive_status,
)
from app.models.vm_status import VMStatus  # noqa: F401
from app.models.cert_trust_schemas import SupersededTrust  # noqa: F401
from app.models.instance_metrics import InstanceMetrics  # noqa: F401


class ResourceUsage(BaseModel):
    """What the cluster reports for one running instance, straight from its state endpoint.

    Each field is named after the LXD key it carries. A percentage needs two samples over time,
    so it lives on InstanceMetrics.
    """
    cpu_time_ns: Optional[int] = Field(
        None, description="Cumulative CPU time consumed since the instance started, in nanoseconds"
    )
    memory_usage: Optional[int] = Field(None, description="Memory in use, in bytes")
    memory_total: Optional[int] = Field(
        None, description="Memory the instance can reach, in bytes. The denominator for a usage bar"
    )
    disk_usage: Optional[Dict[str, int]] = Field(None, description="Disk usage by device")
    network_counters: Optional[Dict[str, Dict[str, int]]] = Field(
        None, 
        description="Network I/O counters by interface"
    )


class InstanceLimitSpecification(BaseModel):
    """One effective LXD instance limit and where it came from."""

    value: Optional[str] = Field(None, description="Effective LXD limit value")
    source: Literal["explicit", "inherited", "default", "unlimited", "unknown"]


class InstanceRootDiskSpecification(BaseModel):
    """Effective root disk allocation without exposing the full device configuration."""

    value: Optional[str] = Field(None, description="Effective root disk size")
    pool: Optional[str] = Field(None, description="Effective storage pool")
    source: Literal["explicit", "inherited", "pool_default", "unknown"]


class InstanceSpecification(BaseModel):
    """Tenant-safe projection of the resources assigned to one visible instance."""

    name: str
    host: str
    project: str
    status: VMStatus
    type: str
    architecture: Optional[str] = None
    cpu: InstanceLimitSpecification
    memory: InstanceLimitSpecification
    root_disk: InstanceRootDiskSpecification
    gpu_count: int = 0
    gpu_devices: List[str] = Field(default_factory=list)


class InstanceInterface(BaseModel):
    """One network interface after profile expansion, with the addresses the guest reports on it."""

    name: str = Field(..., description="Device name")
    network: Optional[str] = Field(None, description="Managed network")
    parent: Optional[str] = Field(None, description="Host interface or bridge; null for Tenant callers")
    mac: Optional[str] = None
    ipv4: Optional[List[str]] = Field(None, description="Null when the guest's addresses were not read")
    ipv6: Optional[List[str]] = None
    fixed_ipv4: Optional[str] = Field(None, description="IPv4 address reserved on the device")
    fixed_ipv6: Optional[str] = Field(None, description="IPv6 address reserved on the device")


class InstanceEffective(BaseModel):
    """What an instance runs with once its profiles are applied. Null means not reported."""

    cpu: InstanceLimitSpecification
    memory: InstanceLimitSpecification
    root_disk: InstanceRootDiskSpecification
    gpu_count: Optional[int] = None
    gpu_devices: List[str] = Field(default_factory=list)
    autostart: Optional[Literal["on", "off", "unset"]] = Field(
        None, description="`unset`: a reboot of the host restores the state the instance had before it"
    )
    secure_boot: Optional[bool] = Field(None, description="Virtual machines only")
    nesting: Optional[bool] = Field(None, description="Containers only; null for Tenant callers")
    privileged: Optional[bool] = Field(None, description="Containers only; null for Tenant callers")
    interfaces: Optional[List[InstanceInterface]] = None


class InstanceSpecificationsResponse(BaseModel):
    """Visible instance specifications plus clusters that could not be read."""

    total: int
    instances: List[InstanceSpecification]
    unreachable_nodes: List[str] = Field(default_factory=list)
    node_errors: Dict[str, str] = Field(default_factory=dict)
    collected_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC time when this projection was assembled",
    )


class VMInfo(BaseModel):
    """Complete VM information response."""
    name: str = Field(..., description="VM name/hostname")
    status: VMStatus = Field(..., description="Current VM status")
    status_code: int = Field(..., description="LXD status code")
    ip_addresses: List[str] = Field(default_factory=list, description="List of IP addresses")
    host: str = Field(..., description="Registered Cluster identifier")
    host_endpoint: Optional[str] = Field(
        None, description="LXD endpoint of the instance's cluster; null for Tenant callers"
    )
    location: Optional[str] = Field(
        None,
        description=(
            "Cluster member the instance runs on, when the target is clustered; null for Tenant "
            "callers"
        ),
    )
    project: Optional[str] = Field(None, description="LXD project name")
    architecture: Optional[str] = Field(None, description="VM architecture")
    created_at: Optional[datetime] = Field(None, description="VM creation timestamp")
    last_used_at: Optional[datetime] = Field(None, description="Last used timestamp")
    description: Optional[str] = Field(None, description="VM description")
    type: str = Field(default="virtual-machine", description="Instance type")
    resources: Optional[ResourceUsage] = Field(None, description="Resource usage stats")
    config: Optional[Dict[str, str]] = Field(None, description="VM configuration")
    devices: Optional[Dict[str, Dict[str, str]]] = Field(
        None,
        description=(
            "Devices set on the instance itself, which is where a root disk size chosen at "
            "create time is stored. Empty when every device comes from a profile."
        ),
    )
    expanded_devices: Optional[Dict[str, Dict[str, str]]] = Field(
        None,
        description=(
            "Devices after profile expansion: what LXD actually applies. Read the effective "
            "root disk from here, since an instance that overrides nothing still has one."
        ),
    )
    effective: Optional[InstanceEffective] = Field(
        None, description="Specifications after profile expansion; absent when the read did not carry them"
    )
    # Internal-only effective values used by the tenant-safe specifications projection. They are
    # excluded from VMInfo responses so the general instance list does not grow a second wire
    # contract or expose the rest of expanded_config.
    effective_cpu_limit: Optional[str] = Field(None, exclude=True)
    effective_memory_limit: Optional[str] = Field(None, exclude=True)
    effective_limits_known: bool = Field(False, exclude=True)
    expanded_devices_known: bool = Field(False, exclude=True)
    # Excluded from every dump, so neither the wire nor a cached list carries it. The monitoring
    # sweep reads it off a fresh recursion=2 list to sample CPU and network rates without a second
    # state request per instance; `live_state_read_at` is when that list was read, which is the
    # sample time for those counters.
    live_state: Optional[Dict[str, Any]] = Field(None, exclude=True)
    live_state_read_at: Optional[float] = Field(None, exclude=True)
    profiles: List[str] = Field(default_factory=list, description="Applied profiles")
    tags: List[str] = Field(default_factory=list, description="Instance tags for organization and filtering")
    
    class Config:
        json_encoders = {
            datetime: lambda v: v.isoformat() if v else None
        }


class FanoutReachability(BaseModel):
    """What a fan-out list could not read, cluster by cluster.

    Every field has a default: a payload cached by an earlier build may carry none of them, and
    a required field would fail every cached read until its TTL expired.
    """
    unreachable_nodes: List[str] = Field(
        default_factory=list,
        description=(
            "Clusters whose entries are missing from this list: never reached, refused, or "
            "the listing itself failed. node_errors says which."
        ),
    )
    partial_nodes: List[str] = Field(
        default_factory=list,
        description="Clusters that answered but lost some rows; node_errors names what was lost",
    )
    late_nodes: List[str] = Field(
        default_factory=list,
        description=(
            "Clusters still reading past the per-cluster wait. Their rows are not in this answer "
            "yet; the read finishes in the background and a later answer includes them."
        ),
    )
    node_errors: Dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Reason per cluster in unreachable_nodes, partial_nodes or late_nodes, prefixed with "
            "unreachable:, forbidden:, error:, partial: or late:. Empty for Tenant callers."
        ),
    )
    collected_at: Optional[datetime] = Field(
        None,
        description=(
            "When this list was read off the clusters. A cached answer keeps the time of its "
            "read. None means unknown."
        ),
    )


class VMListResponse(BaseModel):
    """Response for listing all VMs."""
    total: int = Field(..., description="Total number of VMs (before pagination)")
    vms: List[VMInfo] = Field(..., description="List of VMs")
    nodes: List[str] = Field(..., description="List of connected Cluster identifiers")
    unreachable_nodes: List[str] = Field(
        default_factory=list,
        description="Registered clusters that did not answer, so their instances are absent",
    )
    node_errors: Dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Reason per cluster in unreachable_nodes, prefixed unreachable:, forbidden:, error: "
            "or partial:. Empty for Tenant callers."
        ),
    )
    lxd_count: int = Field(0, description="Number of LXD Clusters online")
    microcloud_count: int = Field(0, description="Number of MicroCloud Clusters online")
    incus_count: int = Field(0, description="Number of Incus Clusters online")
    # Pagination metadata (optional - present when limit > 0)
    offset: int = Field(0, description="Offset of the returned page")
    limit: int = Field(0, description="Page size (0 = all)")
    has_more: bool = Field(False, description="Whether more items exist beyond this page")
    collected_at: Optional[datetime] = Field(
        None,
        description=(
            "When this list was read off the clusters. A cached answer keeps the time of its "
            "read, so a client must show this, not the time it received the body. None means "
            "unknown."
        ),
    )


class VMCreateRequest(BaseModel):
    """Request body for creating a new VM."""
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        json_schema_extra={
            "example": {
                "name": "my-vm",
                "host": "cluster-a",
                "image": "ubuntu:22.04",
                "instance_type": "virtual-machine",
                "profiles": ["default"],
                "cloud_init": "#cloud-config\npackage_update: true",
                "start_on_create": True,
            }
        },
    )

    name: str = Field(
        ...,
        min_length=1,
        max_length=63,
        pattern=LXD_NAME_PATTERN,
        description="VM hostname",
    )
    description: Optional[str] = Field(None, description="Instance description")
    host: str = Field(..., description="Target Cluster identifier")
    image: str = Field(..., description="Image alias or fingerprint")
    image_server: Optional[str] = Field(
        None,
        description="Remote image server URL to pull from (for example, https://images.lxd.canonical.com). "
                    "When set, `image` is treated as a remote alias and pulled. Omit for local images."
    )
    image_protocol: Optional[Literal["simplestreams", "lxd"]] = Field(
        None,
        description="Remote image protocol when image_server is set (default: simplestreams)"
    )
    project: str = Field(
        default="default",
        description="LXD project to create the instance in"
    )
    instance_type: Literal["virtual-machine", "container"] = Field(
        default="virtual-machine",
        description="Instance type: virtual-machine or container"
    )
    profiles: List[str] = Field(
        default_factory=lambda: ["default"],
        description="Profiles to apply"
    )
    config: Optional[Dict[str, str]] = Field(
        None, 
        description="Additional configuration"
    )
    cloud_init: Optional[str] = Field(
        None, 
        description="Cloud-init user-data configuration"
    )
    devices: Optional[Dict[str, Dict[str, str]]] = Field(
        None, 
        description="Device configuration overrides"
    )
    start_on_create: bool = Field(
        default=True, 
        description="Start VM immediately after creation"
    )

    @model_validator(mode="after")
    def _refuse_snapshot_policy_keys(self):
        """Refuse the four LXD snapshot-schedule keys on the console's own create paths.

        important: `snapshots.schedule` is the single key `services/lxd/snapshots.py` derives
        `externally_managed` from. An instance created with it is treated as owned by the metered
        upstream product, so the operator's own snapshot create, restore and delete on it, and a
        copy of it, are refused behind a billing acknowledgement, and every override writes a high
        severity audit row.

        On this model, not only InstanceCreateRequest, so both console create routes refuse the
        keys. The API key surface the upstream product writes them through constructs neither model.
        """
        present = [key for key in POLICY_CONFIG_KEYS if key in (self.config or {})]
        if present:
            raise ValueError(
                f"{', '.join(present)} cannot be set from this console. A snapshot schedule on this "
                "instance is either sold and metered upstream, or created here as an operator "
                "schedule after the instance exists. Remove these keys and create the instance."
            )
        return self

class InstanceCreateRequest(VMCreateRequest):
    """Request body for the dashboard's ``POST /instances``.

    Extends VMCreateRequest with a blank-VM ("no OS") source. `image` stays required on
    VMCreateRequest, which ``POST /vms`` uses, and is optional only here.
    """

    # Optional so a blank VM can be created without one; enforced in _check_source.
    image: Optional[str] = Field(
        None,
        description="Image alias or fingerprint. Omit when source_type is 'none'.",
    )
    source_type: Literal["image", "none"] = Field(
        default="image",
        description=(
            "'image' creates from a base image. 'none' creates a blank VM: an empty "
            "root disk with no OS, to install onto later by attaching an ISO as boot "
            "media and using the console (LXD: `lxc init <name> --empty --vm`)."
        ),
    )
    plan_revision: Optional[str] = Field(
        default=None,
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description=(
            "Opaque revision returned by POST /instances/preflight. When supplied, create "
            "is refused if the effective profiles, devices, or networks changed."
        ),
    )
    acknowledgements: List[Literal["networkless"]] = Field(
        default_factory=list,
        description="Explicit acknowledgements for non-blocking create warnings.",
    )

    model_config = ConfigDict(extra="forbid", strict=True)

    @model_validator(mode="after")
    def _check_source(self):
        if self.source_type == "image":
            if not (self.image or "").strip():
                raise ValueError("image is required when source_type is 'image'")
            return self
        # source_type == "none": LXD can only create an empty root disk for a VM;
        # a container has no OS to boot without a rootfs, so reject it up front.
        if self.instance_type != "virtual-machine":
            raise ValueError(
                "A blank instance (source_type 'none') is only supported for virtual-machine"
            )
        if (self.image or "").strip():
            raise ValueError("image must be omitted when source_type is 'none'")
        if self.image_server:
            raise ValueError("image_server must be omitted when source_type is 'none'")
        return self


class VMCreateResponse(BaseModel):
    """Response after VM creation."""
    success: bool
    message: str
    vm: Optional[VMInfo] = None
    operation_id: Optional[str] = None
    job_id: Optional[str] = None
    status: Literal["accepted", "unknown"] = "accepted"


class InstanceCreatePreflightIssue(BaseModel):
    """A structured create blocker or warning that the form can place by a field."""

    code: str
    field: Optional[str] = None
    message: str
    acknowledgement_required: bool = False

    model_config = ConfigDict(extra="forbid")


class InstanceCreateEffectiveSummary(BaseModel):
    """Safe effective state that explains what the daemon will receive."""

    profiles: List[str] = Field(default_factory=list)
    nic_names: List[str] = Field(default_factory=list)
    root_device: Optional[str] = None

    model_config = ConfigDict(extra="forbid")


class InstanceCreatePreflightResponse(BaseModel):
    """Read-only verdict for a dashboard instance create."""

    ready: bool
    plan_revision: str
    blockers: List[InstanceCreatePreflightIssue] = Field(default_factory=list)
    warnings: List[InstanceCreatePreflightIssue] = Field(default_factory=list)
    required_acknowledgements: List[Literal["networkless"]] = Field(default_factory=list)
    effective: InstanceCreateEffectiveSummary

    model_config = ConfigDict(extra="forbid")


class VMActionRequest(BaseModel):
    """Request for VM lifecycle actions."""
    host: str = Field(..., description="LXD host where VM resides")
    project: Optional[str] = Field(None, description="LXD project where VM resides")
    force: bool = Field(default=False, description="Force the action")
    # Bounded so a graceful stop/restart can't hold an HTTP request (and its
    # uvicorn worker) open indefinitely: LXD keeps the operation request open for
    # the whole wait, so an unbounded timeout is a trivial worker-exhaustion DoS.
    timeout: int = Field(default=30, ge=1, le=600, description="Action timeout in seconds (1-600)")


class VMActionResponse(BaseModel):
    """Response for VM lifecycle actions."""
    success: bool
    message: str
    vm_name: str
    action: str
    new_status: Optional[VMStatus] = None


class ImageInfo(BaseModel):
    """LXD image information."""
    fingerprint: str = Field(..., description="Image fingerprint")
    aliases: List[str] = Field(default_factory=list, description="Image aliases")
    description: str = Field(default="", description="Image description")
    architecture: str = Field(..., description="Image architecture")
    size: int = Field(..., description="Image size in bytes")
    upload_date: Optional[datetime] = Field(None, description="Upload timestamp")
    public: bool = Field(default=False, description="Whether image is public")
    # important: a fallback only. `services/lxd/images.py` always passes the daemon's value, so
    # this applies when LXD reports an image without a type. A required field would turn one
    # malformed image into a 500 for the whole list. The value must match SEED_TYPE_FALLBACK in
    # frontend/src/components/instance-create/prefill.ts, the type a row action seeds.
    type: str = Field(default="container", description="Image type")
    # important: the image list's Flags column reads `cached` and `auto_update`, and
    # response_model strips anything not declared here.
    cached: bool = Field(default=False, description="Whether the image was pulled from a remote")
    auto_update: bool = Field(default=False, description="Whether the image auto-updates from its source")
    created_at: Optional[datetime] = Field(None, description="Creation timestamp")
    last_used_at: Optional[datetime] = Field(None, description="Last time an instance used this image")
    expires_at: Optional[datetime] = Field(None, description="Expiry timestamp for a cached image")
    profiles: List[str] = Field(default_factory=list, description="Profiles applied to instances from this image")
    # The store that holds the image: a project's own when it isolates images
    # (features.images), else default. LXD resolves an instance's image inside the target
    # project alone, so a create needs an image from the store that project reads.
    project: str = Field(default="default", description="LXD project whose image store holds this image")


class ImageListResponse(BaseModel):
    """Response for listing images."""
    host: str
    images: List[ImageInfo]
    total: int
    project: Optional[str] = Field(
        default=None,
        description=(
            "The store that was read when one project was asked for: the project itself when "
            "it isolates images, else default. None for an all-projects read."
        ),
    )
    complete: bool = Field(
        default=True,
        description="False when not every project's store could be read, so the list is partial.",
    )
    reachable: bool = Field(
        default=True,
        description=(
            "False when this host could not be reached. Without it an empty list is "
            "indistinguishable from a host that never answered, which is how an outage "
            "reads as 'this host has nothing'."
        ),
    )
    error: Optional[str] = Field(
        default=None, description="Why the host could not be reached, when it could not."
    )




class RemoteImageInfo(BaseModel):
    """A browsable image from a remote (simplestreams) image server.

    One row per (distribution, release, variant, architecture, type).
    """
    distribution: str = ""
    release: str = ""
    variant: str = "default"
    architecture: str = ""
    type: str = ""  # container | virtual-machine
    alias: str = Field("", description="Alias to pull by (e.g. ubuntu/24.04)")
    source: str = ""  # ex; Custom, Ubuntu
    server: str = ""  # remote server URL to pull from
    fingerprint: str = ""  # LXD image fingerprint (for cached detection)
    engines: List[str] = Field(default_factory=lambda: ["lxd"], description="Engines that can pull this image: lxd, incus")


class RemoteImageListResponse(BaseModel):
    """Response for listing remote (simplestreams) images across remotes."""
    images: List[RemoteImageInfo]
    total: int


class GPUDRMInfo(BaseModel):
    """Direct Rendering Manager (DRM) info for GPU."""
    id: Optional[int] = Field(None, description="DRM card ID")
    card_name: Optional[str] = Field(None, description="Card device name (for example, 'card0')")
    card_device: Optional[str] = Field(None, description="Card device number")
    control_name: Optional[str] = Field(None, description="Control device name")
    control_device: Optional[str] = Field(None, description="Control device number")
    render_name: Optional[str] = Field(None, description="Render device name (for example, 'renderD128')")
    render_device: Optional[str] = Field(None, description="Render device number")


class GPUNvidiaInfo(BaseModel):
    """NVIDIA-specific GPU information."""
    cuda_version: Optional[str] = Field(None, description="CUDA API version")
    nvrm_version: Optional[str] = Field(None, description="NVRM driver version")
    brand: Optional[str] = Field(None, description="Brand name (for example, 'GeForce', 'Quadro')")
    model: Optional[str] = Field(None, description="Model name")
    # important: a GPU UUID is a per-device serial, and this model rides GET /nodes, which a
    # Tenant can read, so it is never serialized. gpu_model.py matches cards on the raw LXD dict.
    uuid: Optional[str] = Field(None, description="GPU UUID; internal only, never serialized", exclude=True)
    architecture: Optional[str] = Field(None, description="Architecture generation")
    card_name: Optional[str] = Field(None, description="Card device name (for example, 'nvidia0')")
    card_device: Optional[str] = Field(None, description="Card device number")


class GPUSRIOVInfo(BaseModel):
    """SR-IOV information for GPU."""
    current_vfs: int = Field(0, description="Number of VFs currently configured")
    maximum_vfs: int = Field(0, description="Maximum number of supported VFs")
    vfs_count: int = Field(0, description="Number of VF GPU cards available")


class GPUMdevProfile(BaseModel):
    """Mediated device (mdev) profile for vGPU."""
    name: str = Field(..., description="Profile name")
    api: Optional[str] = Field(None, description="Mechanism used (for example, 'vfio-pci')")
    available: int = Field(0, description="Number of available devices")
    description: Optional[str] = Field(None, description="Profile description")
    devices: List[str] = Field(default_factory=list, description="List of existing device UUIDs")


class GPUCardInfo(BaseModel):
    """Detailed GPU card information from LXD resources."""
    index: int = Field(0, description="Position in the reported card list, not a device selector")
    id: Optional[int] = Field(None, description="DRM card id: the value LXD accepts as a gpu device 'id'")
    driver: Optional[str] = Field(None, description="Kernel driver (for example, 'nvidia', 'i915', 'amdgpu')")
    driver_version: Optional[str] = Field(None, description="Driver version")
    pci_address: Optional[str] = Field(None, description="PCI address (for example, '0000:00:02.0')")
    usb_address: Optional[str] = Field(None, description="USB address for USB GPUs")

    vendor: Optional[str] = Field(None, description="Vendor name (for example, 'NVIDIA Corporation')")
    vendor_id: Optional[str] = Field(None, description="PCI vendor ID (for example, '10de')")
    product: Optional[str] = Field(None, description="Product name (for example, 'GeForce RTX 3080')")
    product_id: Optional[str] = Field(None, description="PCI product ID")

    numa_node: Optional[int] = Field(None, description="NUMA node number")

    in_use: bool = Field(False, description="Whether this GPU is currently in use by an instance")
    used_by: Optional[str] = Field(None, description="Instance name using this GPU (if in use)")

    # Classification: compute or display, integrated or discrete. A Tegra/Jetson iGPU enumerates
    # two DRM cards (display controller and compute); only the compute card is allocatable.
    gpu_class: str = Field("unknown", description="'compute' | 'integrated' | 'display' | 'unknown'")
    is_compute: bool = Field(False, description="True for a compute-capable (sellable) GPU")
    is_integrated: bool = Field(False, description="True when the GPU shares system Memory; orthogonal to gpu_class")
    attachable: bool = Field(False, description="True when an operator may pass this card into an instance")
    model_name: Optional[str] = Field(None, description="Human GPU model (ex; 'NVIDIA Jetson Orin NX')")
    memory_total: Optional[int] = Field(None, description="GPU memory in bytes (for integrated GPUs, equals system Memory)")
    memory_shared: bool = Field(False, description="True when GPU memory is unified/shared with system Memory")

    drm: Optional[GPUDRMInfo] = Field(None, description="Direct Rendering Manager info")

    nvidia: Optional[GPUNvidiaInfo] = Field(None, description="NVIDIA-specific information")

    sriov: Optional[GPUSRIOVInfo] = Field(None, description="SR-IOV information")

    mdev_profiles: List[GPUMdevProfile] = Field(default_factory=list, description="Available mdev profiles for vGPU")



class GpuCardListResponse(BaseModel):
    """Response for listing a node's GPUs (instance-create passthrough picker)."""
    host: str
    gpus: List[GPUCardInfo] = Field(default_factory=list, description="Every detected card, incl. display controllers")
    total: int = Field(0, description="Total cards detected")
    compute_total: int = Field(0, description="Cards that count as compute capacity")

# Detected hardware (Technologies page). Every model below is an allowlist with extra="forbid".
# GET /1.0/resources carries asset identifiers (system UUID and serial, chassis, board and disk
# serials, WWN, device path, NIC MAC addresses) and the page is open to Tenants, so none of them
# may leave the backend; a new identifier from a future LXD release has to be named here first.
# Built only by services/lxd/hardware.py:build_hardware_profile.


class FirmwareInfo(BaseModel):
    """System firmware (BIOS or UEFI)."""
    model_config = ConfigDict(extra="forbid")
    vendor: Optional[str] = Field(None, description="Firmware vendor")
    version: Optional[str] = Field(None, description="Firmware version")
    date: Optional[str] = Field(None, description="Firmware release date, as the node reports it")


class ChassisInfo(BaseModel):
    """Enclosure description, without the chassis serial."""
    model_config = ConfigDict(extra="forbid")
    vendor: Optional[str] = Field(None, description="Chassis vendor")
    type: Optional[str] = Field(None, description="Chassis type (ex; 'Rack Mount Chassis')")
    version: Optional[str] = Field(None, description="Chassis version")


class MotherboardInfo(BaseModel):
    """Mainboard description, without the board serial."""
    model_config = ConfigDict(extra="forbid")
    vendor: Optional[str] = Field(None, description="Motherboard vendor")
    product: Optional[str] = Field(None, description="Motherboard product name")
    version: Optional[str] = Field(None, description="Motherboard version")


class SystemInfo(BaseModel):
    """The machine itself.

    Absent rather than blank when the node omits the section (nested containers report no DMI)
    or when MicroCloud members disagree. System UUID, serial and SKU have no field here and never
    reach the client.
    """
    model_config = ConfigDict(extra="forbid")
    vendor: Optional[str] = Field(None, description="System vendor (ex; 'Dell Inc.')")
    product: Optional[str] = Field(None, description="System product (ex; 'PowerEdge R650')")
    family: Optional[str] = Field(None, description="Product family")
    version: Optional[str] = Field(None, description="System version")
    type: Optional[str] = Field(None, description="System type as the node reports it")
    firmware: Optional[FirmwareInfo] = Field(None, description="Firmware detail")
    chassis: Optional[ChassisInfo] = Field(None, description="Chassis detail")
    motherboard: Optional[MotherboardInfo] = Field(None, description="Motherboard detail")


class CPUSocketInfo(BaseModel):
    """One populated socket. Cores and threads are counted, never inferred."""
    model_config = ConfigDict(extra="forbid")
    socket: Optional[int] = Field(None, description="Socket number; None on a cluster fold, where it means nothing")
    name: Optional[str] = Field(None, description="CPU model name as the node reports it")
    vendor: Optional[str] = Field(None, description="Normalized vendor, or the raw string when it matches nothing known")
    cores: int = Field(0, description="Physical cores in this socket")
    threads: int = Field(0, description="Hardware threads in this socket")
    frequency: Optional[int] = Field(None, description="Base frequency in MHz")
    frequency_turbo: Optional[int] = Field(None, description="Turbo frequency in MHz")
    member: Optional[str] = Field(None, description="MicroCloud member this socket belongs to; None for a single host")


class CPUTopology(BaseModel):
    """Counted by walking sockets, cores and threads. cpu.total is not a core count."""
    model_config = ConfigDict(extra="forbid")
    architectures: List[str] = Field(default_factory=list, description="Distinct detected architectures; empty when none was reported, never defaulted")
    total: int = Field(0, description="Hardware threads reported by the Cluster or Cluster member")
    cores: int = Field(0, description="Physical cores summed over every socket; 0 when no topology was reported")
    threads: int = Field(0, description="Hardware threads summed over every core; 0 when no topology was reported")
    numa_nodes: int = Field(0, description="Distinct NUMA nodes seen on CPU threads; 0 when unreported")
    sockets: List[CPUSocketInfo] = Field(default_factory=list, description="Per-socket detail")


class MemoryTopology(BaseModel):
    """Memory totals, including hugepages."""
    model_config = ConfigDict(extra="forbid")
    total: int = Field(0, description="Total memory in bytes")
    used: int = Field(0, description="Used memory in bytes")
    free: int = Field(0, description="Total minus used, floored at zero")
    hugepages_total: int = Field(0, description="Total hugepage bytes")
    hugepages_used: int = Field(0, description="Used hugepage bytes")
    hugepages_size: int = Field(0, description="Hugepage size in bytes")


class NetworkPortInfo(BaseModel):
    """One NIC port. The MAC address is dropped in the backend."""
    model_config = ConfigDict(extra="forbid")
    id: Optional[str] = Field(None, description="Interface name (ex; 'eno1')")
    port: Optional[int] = Field(None, description="Port number on the card")
    protocol: Optional[str] = Field(None, description="Port protocol")
    port_type: Optional[str] = Field(None, description="Port type (ex; 'twisted pair')")
    transceiver_type: Optional[str] = Field(None, description="Transceiver type")
    auto_negotiation: Optional[bool] = Field(None, description="Auto-negotiation enabled")
    link_detected: Optional[bool] = Field(None, description="Carrier detected")
    link_speed: Optional[int] = Field(None, description="Negotiated link speed in Mbit/s")
    link_duplex: Optional[str] = Field(None, description="Link duplex")


class NetworkCardInfo(BaseModel):
    """One detected network card."""
    model_config = ConfigDict(extra="forbid")
    vendor: Optional[str] = Field(None, description="Card vendor")
    vendor_id: Optional[str] = Field(None, description="PCI vendor ID")
    product: Optional[str] = Field(None, description="Card product name")
    product_id: Optional[str] = Field(None, description="PCI product ID")
    driver: Optional[str] = Field(None, description="Kernel driver")
    driver_version: Optional[str] = Field(None, description="Driver version")
    firmware_version: Optional[str] = Field(None, description="Card firmware version")
    pci_address: Optional[str] = Field(None, description="PCI address")
    numa_node: Optional[int] = Field(None, description="NUMA node")
    ports: List[NetworkPortInfo] = Field(default_factory=list, description="Ports on this card")
    member: Optional[str] = Field(None, description="MicroCloud member this card belongs to; None for a single host")


class StorageDeviceInfo(BaseModel):
    """One physical disk. Serial, WWN and device path are dropped in the backend."""
    model_config = ConfigDict(extra="forbid")
    id: Optional[str] = Field(None, description="Kernel device name (ex; 'nvme0n1')")
    device: Optional[str] = Field(None, description="Device major and minor")
    model: Optional[str] = Field(None, description="Disk model")
    type: Optional[str] = Field(None, description="Bus type (ex; 'nvme', 'sata')")
    size: int = Field(0, description="Capacity in bytes")
    numa_node: Optional[int] = Field(None, description="NUMA node")
    removable: Optional[bool] = Field(None, description="Removable media")
    read_only: Optional[bool] = Field(None, description="Read-only device")
    firmware_version: Optional[str] = Field(None, description="Disk firmware version")
    block_size: Optional[int] = Field(None, description="Logical block size in bytes")
    rpm: Optional[int] = Field(None, description="Rotational speed; 0 means solid state. The node reports rpm, not a boolean")
    partitions: int = Field(0, description="Number of partitions; the partition table itself is not emitted")
    member: Optional[str] = Field(None, description="MicroCloud member this disk belongs to; None for a single host")


class HardwareProfile(BaseModel):
    """Detected hardware for one host, or for one whole MicroCloud cluster.

    Nothing is defaulted to a plausible value: an unreported architecture is an empty list and
    an unreported system block is None. GPU cards are not repeated here; NodeResources.gpu_cards
    carries them from the inventory in services/lxd/gpu.py.
    """
    model_config = ConfigDict(extra="forbid")
    scope: str = Field("node", description="'node' for one host, 'cluster' when folded over MicroCloud members")
    member_count: int = Field(1, description="Hosts this profile describes")
    detected: bool = Field(False, description="False when the node returned nothing usable, so the UI shows nothing rather than zeros")
    system: Optional[SystemInfo] = Field(None, description="Absent when the node omits the section, or when cluster members disagree")
    cpu: CPUTopology = Field(default_factory=CPUTopology, description="CPU topology")
    memory: MemoryTopology = Field(default_factory=MemoryTopology, description="Memory totals")
    networks: List[NetworkCardInfo] = Field(default_factory=list, description="Detected network cards")
    storage_devices: List[StorageDeviceInfo] = Field(default_factory=list, description="Detected physical disks")
    storage_types: List[str] = Field(default_factory=list, description="Distinct disk classes; the same helper /regions uses")


class NodeResources(BaseModel):
    """Registered Cluster resource information."""
    cpu_total: int = Field(0, description="Hardware threads")
    cpu_used: int = Field(0, description="vCPUs allocated to running instances (the sum of their limits.cpu); may exceed cpu_total")
    cpu_available: int = Field(0, description="Threads not yet allocated; 0 once the host is over-committed, never negative")
    cpu_allocated: int = Field(0, description="Same figure as cpu_used, named for what it is")
    cpu_allocation_ratio: float = Field(0.0, description="cpu_allocated / cpu_total; above 1.0 the host is over-committed, which KVM allows")
    cpu_overcommitted: bool = Field(False, description="True when cpu_allocated exceeds cpu_total")
    cpu_sockets: int = Field(0, description="Number of CPU sockets")
    memory_total: int = Field(0, description="Total memory in bytes")
    memory_used: int = Field(0, description="Used memory in bytes")
    memory_available: int = Field(0, description="Available memory in bytes")
    gpu_total: int = Field(0, description="Total compute GPUs (sellable; excludes display-only DRM cards)")
    gpu_used: int = Field(0, description="Compute GPUs currently allocated to instances")
    gpu_available: int = Field(0, description="Available compute GPUs")
    gpu_cards: List[GPUCardInfo] = Field(default_factory=list, description="Detailed GPU card information (all cards, incl. display)")
    gpu_cards_total: int = Field(0, description="Total DRM/GPU cards detected (incl. display controllers)")
    gpu_integrated_total: int = Field(0, description="Integrated graphics cards: attachable, not counted as capacity")
    gpu_display_total: int = Field(0, description="Display-only controllers detected")
    gpu_unknown_total: int = Field(0, description="Cards whose driver could not be classified")
    gpu_vendors: List[str] = Field(default_factory=list, description="Vendors of the compute GPUs")
    gpu_models: List[str] = Field(default_factory=list, description="Models of the compute GPUs")
    gpu_utilization_supported: bool = Field(False, description="LXD reports allocation only; there is no GPU telemetry")
    # On a clustered host `storage_total` is usable capacity, with a shared backing store
    # counted once rather than per member. `storage_raw_total` keeps the per-member sum.
    # On a standalone host the two are equal. See services/lxd/storage_model.py.
    storage_total: int = Field(0, description="Usable storage in bytes: a shared pool counted once")
    storage_used: int = Field(0, description="Used storage in bytes, on the same basis as storage_total")
    storage_available: int = Field(0, description="Available storage in bytes")
    storage_raw_total: int = Field(0, description="Every member's every pool added up. Overstates a cluster with shared storage; kept so no reader loses the number it had")
    storage_raw_used: int = Field(0, description="Used, on the raw basis")
    storage_pools: List[Dict[str, Any]] = Field(default_factory=list, description="Storage pools info. Each row carries its scope (shared or local) and the members it was read from")
    # important: a partial read must not pass for a smaller measurement. `degraded` marks the
    # affected numbers as floors, so a cluster that lost its storage read is not shown as empty.
    degraded: bool = Field(False, description="At least one part of this read did not come back, so the affected numbers are floors rather than measurements")
    degraded_parts: List[str] = Field(default_factory=list, description="Which parts were lost: 'storage', 'storage:<pool>'")
    hardware: Optional[HardwareProfile] = Field(None, description="Detected hardware, identifier-stripped. None when the Cluster did not answer, which must not look like an empty profile")
    collected_at: Optional[datetime] = Field(None, description="When this sample was read off the cluster. None means unknown, which a client must not render as \"now\"")


class MemberResources(BaseModel):
    """Cluster member resource information."""
    member_name: str = Field(..., description="Cluster member name")
    cpu_total: int = Field(0, description="Hardware CPU threads on this member")
    cpu_used: int = Field(0, description="vCPUs allocated to the running instances placed here (the sum of their expanded limits.cpu); may exceed cpu_total")
    cpu_available: int = Field(0, description="Threads not yet allocated; 0 once the member is over-committed, never negative")
    cpu_usage_percent: float = Field(0.0, description="Allocation as a percentage of threads; above 100 the member is over-committed")
    cpu_allocated: int = Field(0, description="Same figure as cpu_used, named for what it is")
    cpu_allocation_ratio: float = Field(0.0, description="cpu_allocated / cpu_total; above 1.0 the member is over-committed, which KVM allows")
    cpu_overcommitted: bool = Field(False, description="True when cpu_allocated exceeds cpu_total")
    memory_total: int = Field(0, description="Total memory in bytes")
    memory_used: int = Field(0, description="Used memory in bytes")
    memory_available: int = Field(0, description="Available memory in bytes")
    memory_usage_percent: float = Field(0.0, description="Memory usage percentage")
    gpu_total: int = Field(0, description="Total compute GPUs (sellable; excludes display-only DRM cards)")
    gpu_used: int = Field(0, description="Compute GPUs currently allocated to instances")
    gpu_available: int = Field(0, description="Available compute GPUs")
    gpu_cards: List[GPUCardInfo] = Field(default_factory=list, description="Detailed GPU card information (all cards, incl. display)")
    gpu_cards_total: int = Field(0, description="Total DRM/GPU cards detected (incl. display controllers)")
    gpu_integrated_total: int = Field(0, description="Integrated graphics cards: attachable, not counted as capacity")
    gpu_display_total: int = Field(0, description="Display-only controllers detected")
    gpu_unknown_total: int = Field(0, description="Cards whose driver could not be classified")
    gpu_vendors: List[str] = Field(default_factory=list, description="Vendors of the compute GPUs")
    gpu_models: List[str] = Field(default_factory=list, description="Models of the compute GPUs")
    gpu_utilization_supported: bool = Field(False, description="LXD reports allocation only; there is no GPU telemetry")
    storage_total: int = Field(0, description="Total storage in bytes")
    storage_used: int = Field(0, description="Used storage in bytes")
    storage_available: int = Field(0, description="Available storage in bytes")
    storage_usage_percent: float = Field(0.0, description="Storage usage percentage")
    storage_local_total: int = Field(0, description="Bytes in pools local to this member (its own disks)")
    storage_local_used: int = Field(0, description="Used bytes in this member's local pools")
    storage_shared_total: int = Field(
        0,
        description=(
            "Bytes in cluster-wide pools (ceph and the like) reachable from this member. Counted "
            "once at cluster level; every member reports the same store."
        ),
    )
    storage_shared_used: int = Field(0, description="Used bytes in the cluster-wide pools")
    storage_partial: bool = Field(
        False,
        description="True when a pool's space could not be read for this member, so the storage figures are a floor",
    )
    storage_pools: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Storage pools info; each row carries scope (local or shared) and members",
    )
    instances_count: int = Field(0, description="Number of instances on this member")
    instances_running: int = Field(0, description="Number of running instances")
    instances_partial: bool = Field(
        False,
        description=(
            "True when the instance read could not cover every project, so the counts and "
            "the GPU allocation below them are a floor rather than a total. An undercount "
            "reads as free capacity, so it is never reported silently."
        ),
    )
    collected_at: Optional[datetime] = Field(None, description="When this sample was read off the cluster. None means unknown, which a client must not render as \"now\"")
    # These two say which numbers are floors. A zero from a partial read would render as
    # "0 B / 0 B" and read as a member with no storage.
    degraded: bool = Field(False, description="At least one part of this read did not come back, so the affected numbers are floors rather than measurements")
    degraded_parts: List[str] = Field(default_factory=list, description="Which parts were lost: 'storage', 'storage:<pool>', 'instances'")


class HypervisorNewerTrack(BaseModel):
    """Another track with a newer release than the Cluster's own: a newer LTS, or the feature track."""
    track: str = Field(..., description="The track as a phrase: '6.x', '5.21 LTS', '7.0 LTS', 'stable'")
    version: str = Field(..., description="The newest stable release on that track")
    channel: str = Field(..., description="Snap channel (LXD) or Zabbly repository (Incus)")
    lts: bool = Field(..., description="Whether that track is a long-term support series")


class HypervisorMemberVersion(BaseModel):
    """One cluster member's own hypervisor version, listed while the members differ."""
    member: str
    version: str


class HypervisorRelease(BaseModel):
    """How the Cluster's hypervisor version compares with the newest release on its own track
    (services/hypervisor_releases/). Computed on each read from the stored feeds."""
    status: Literal["latest", "update_available", "ahead", "not_checked"] = Field(
        ...,
        description=(
            "latest: the newest stable release on its track; update_available: that track has a "
            "newer one (or the track is retired); ahead: newer than the track's stable release; "
            "not_checked: no verdict, see reason"
        ),
    )
    reason: Optional[Literal["feed_unreachable", "stale_feed", "unknown_version", "unknown_track"]] = None
    engine: Optional[Literal["LXD", "Incus"]] = None
    track: Optional[str] = Field(None, description="The Cluster's track as a phrase: '5.21 LTS', '6.x', '7.0 LTS', 'stable'")
    lts: Optional[bool] = None
    track_retired: bool = Field(False, description="The running feature release's track gets no more updates; `channel` is the LTS to move to")
    latest_version: Optional[str] = None
    released_at: Optional[datetime] = Field(None, description="When that release reached the stable channel (LXD only)")
    channel: Optional[str] = Field(None, description="Snap channel (LXD) or Zabbly repository (Incus) that carries latest_version")
    newer_track: Optional[HypervisorNewerTrack] = None
    checked_at: Optional[datetime] = Field(None, description="When the feed this verdict uses was last read successfully")
    attempted_at: Optional[datetime] = Field(None, description="When the feed was last tried, successful or not")
    mixed_versions: bool = Field(
        False,
        description="The members run different versions (a rolling upgrade); the verdict is for the oldest member",
    )
    members: Optional[List[HypervisorMemberVersion]] = Field(
        None, description="Each member's version, oldest first, only while they differ"
    )
    security_update: Optional[bool] = Field(
        None,
        description=(
            "The build (the oldest member's) predates a published security fix on its line; "
            "null when no security baseline is wired for the engine (core/engine_baseline.py)"
        ),
    )
    security_fixed_in: Optional[str] = Field(None, description="The first build of its line with that fix")


class NodeStatus(BaseModel):
    """Registered LXD Cluster status information."""
    name: str = Field(..., description="Registered Cluster identifier")
    endpoint: str = Field(..., description="Cluster API endpoint")
    connected: bool = Field(..., description="Whether the Cluster is authenticated and reachable")
    node_type: Optional[str] = Field(None, description="Hypervisor family reported by the Cluster")
    clustered: Optional[bool] = Field(
        None,
        description=(
            "Whether the host reports itself as part of a cluster. None means not determined, "
            "which is the case whenever the connection is not authenticated."
        ),
    )
    server_version: Optional[str] = None
    api_version: Optional[str] = None
    hypervisor_release: Optional[HypervisorRelease] = Field(
        None, description="Release verdict for server_version; None when the check is turned off or the Cluster is not connected"
    )
    auth: Optional[str] = None
    environment: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    resources: Optional[NodeResources] = None
    tags: List[str] = Field(default_factory=list, description="Cluster tags for organization and filtering")
    display_name: Optional[str] = Field(None, description="Custom display name for the Cluster")
    reachable: Optional[bool] = Field(
        None,
        description=(
            "Whether the Cluster answered our probe. connected=False with reachable=True means it "
            "answered and refused our certificate; reachable=False means it never answered."
        ),
    )

    @computed_field
    @property
    def status(self) -> ClusterStatus:
        """The single status vocabulary, so no client has to re-derive it from booleans."""
        return derive_status(
            connected=self.connected, reachable=self.reachable, auth=self.auth, error=self.error
        )[0]

    @computed_field
    @property
    def cpu_cores(self) -> Optional[int]:
        """Hardware thread count; the legacy wire field name is retained for compatibility."""
        return self.resources.cpu_total if self.resources else None
    
    @computed_field
    @property
    def ram_total_gb(self) -> Optional[float]:
        """Memory in GiB; the legacy ``ram_total_gb`` wire name is retained for compatibility."""
        if self.resources and self.resources.memory_total:
            return round(self.resources.memory_total / 1024 / 1024 / 1024, 2)
        return None
    
    @computed_field
    @property
    def gpus(self) -> Optional[int]:
        """Compute GPUs; resources.gpu_cards_total carries the detected card count."""
        return self.resources.gpu_total if self.resources else None


class NodesStatusResponse(BaseModel):
    """Response for registered Cluster status checks."""
    nodes: List[NodeStatus]
    all_connected: bool
    collected_at: Optional[datetime] = Field(None, description="When this fan-out was built. Per-node sample times live on NodeResources.collected_at; this one also covers nodes that never answered and so carry no resources at all")


class ClusterAvailability(BaseModel):
    """One row for a cluster picker: can an operator act on this cluster right now, and if not why.

    Carries no resources, GPU inventory or environment; /nodes serves hardware detail.
    """
    name: str = Field(..., description="Cluster id. The exact value a create request sends as its node")
    display_name: str = Field(..., description="Label to show; falls back to the id")
    endpoint: Optional[str] = Field(
        None,
        description="Hypervisor API endpoint; omitted from the Tenant projection",
    )
    status: ClusterStatus = Field(..., description="Current connection status")
    reason_code: AvailabilityReason = Field(
        AvailabilityReason.UNKNOWN,
        description="Machine-readable reason. Clients key their copy off this, never off `reason`.",
    )
    reason: Optional[str] = Field(
        None, max_length=200, description="One short sentence for the operator. Never a stack trace."
    )
    node_type: Optional[str] = Field(None, description="Hypervisor family, when known")
    checked_at: datetime = Field(..., description="When this row was last established")

    @computed_field
    @property
    def available(self) -> bool:
        """The single boolean a picker keys its treatment on."""
        return self.status == ClusterStatus.ONLINE


class ClusterAvailabilityResponse(BaseModel):
    """Availability of every cluster in the caller's org scope.

    A cluster that did not answer is listed with status=offline, never omitted, so it does not
    look deregistered.
    """
    clusters: List[ClusterAvailability]
    online_count: int
    total_count: int
    source: Literal["nodes_cache", "availability_cache", "probe"] = Field(
        ..., description="Which path produced this body. Diagnostic; clients ignore it."
    )
    generated_at: datetime


class AvailableCluster(BaseModel):
    """One row in the cluster picker that scopes an API key.

    `id` is the cluster id a grant stores, `name` is what an operator sees, `server_type` is the
    hypervisor family. A null `status` means reachability could not be established, which is not
    the same as offline; a client renders it with no marking.
    """
    id: str = Field(..., description="Cluster id. The exact value a grant stores as cluster_id")
    name: str = Field(..., description="Display name; falls back to the id")
    endpoint: Optional[str] = Field(None, description="Hypervisor API endpoint")
    server_type: Optional[str] = Field(None, description="Hypervisor family, when known")
    status: Optional[ClusterStatus] = Field(
        None, description="Connection status, or null when reachability is unavailable"
    )
    reason_code: Optional[AvailabilityReason] = Field(
        None,
        description="Machine-readable reason. Clients key their copy off this, never off `reason`.",
    )
    reason: Optional[str] = Field(
        None, max_length=200, description="One short sentence for the operator. Never a stack trace."
    )
    checked_at: Optional[datetime] = Field(None, description="When the status was established")

    @computed_field
    @property
    def available(self) -> Optional[bool]:
        """True, False, or null when there is no status to judge."""
        if self.status is None:
            return None
        return self.status == ClusterStatus.ONLINE


class AvailableClustersResponse(BaseModel):
    """Clusters an API key may be scoped to.

    Every cluster in the caller's org scope is listed, whatever its state, so a grant on an
    unreachable cluster stays visible and revocable.
    """
    clusters: List[AvailableCluster]


class NodeUpdateRequest(BaseModel):
    """Request body for updating Cluster metadata."""
    display_name: str = Field(..., min_length=1, description="Display name for the Cluster")

    class Config:
        json_schema_extra = {
            "example": {
                "display_name": "Production Cluster 1"
            }
        }


class NodeUpdateResponse(BaseModel):
    """Response after a Cluster metadata update."""
    success: bool
    message: str
    node_name: str
    display_name: str


class ErrorResponse(BaseModel):
    """Standard error response."""
    error: str
    detail: Optional[str] = None
    code: Optional[str] = None


class ProjectInfo(BaseModel):
    """LXD project information."""
    name: str = Field(..., description="Project name")
    description: Optional[str] = Field(None, description="Project description")
    config: Optional[Dict[str, str]] = Field(None, description="Project configuration")
    used_by: List[str] = Field(default_factory=list, description="Resources using this project")
    host: str = Field(..., description="Registered Cluster identifier")
    tags: List[str] = Field(default_factory=list, description="Project tags for organization and filtering")


class ProjectUsageLimits(BaseModel):
    """A project's limits, None where unset."""
    cpu: Optional[int] = Field(None, description="limits.cpu: vCPUs the project's instances may allocate in total")
    memory_bytes: Optional[int] = Field(None, description="limits.memory in bytes")
    instances: Optional[int] = Field(None, description="limits.instances")
    containers: Optional[int] = Field(None, description="limits.containers")
    virtual_machines: Optional[int] = Field(None, description="limits.virtual-machines")
    disk_bytes: Optional[int] = Field(None, description="limits.disk in bytes")


class ProjectUsageUsed(BaseModel):
    """What the project's instances already allocate, summed the way LXD sums it."""
    cpu: int = Field(0, description="Sum of every instance's expanded limits.cpu, whatever its state")
    memory_bytes: int = Field(0, description="Sum of every instance's expanded limits.memory in bytes")
    instances: int = Field(0)
    containers: int = Field(0)
    virtual_machines: int = Field(0)


class ProjectUsageResponse(BaseModel):
    """How much of each project limit is allocated. Aggregates only, never an instance name."""
    host: str
    project: str
    limits: ProjectUsageLimits
    used: ProjectUsageUsed
    complete: bool = Field(True, description="False when the instance read failed: the limits are real, the usage is a floor of zero")
    collected_at: datetime


class ProjectListResponse(BaseModel):
    """Response for listing projects."""
    host: str
    projects: List[ProjectInfo]
    total: int
    reachable: bool = Field(
        default=True,
        description=(
            "False when this host could not be reached. Without it an empty list is "
            "indistinguishable from a host that never answered, which is how an outage "
            "reads as 'this host has nothing'."
        ),
    )
    error: Optional[str] = Field(
        default=None, description="Why the host could not be reached, when it could not."
    )


class ProjectCreateRequest(BaseModel):
    """Request body for creating a new project."""
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        json_schema_extra={
            "example": {
                "name": "production",
                "host": "node1",
                "description": "Production environment",
                "config": {
                    "features.images": "true",
                    "features.profiles": "true",
                    "features.storage.volumes": "true",
                },
                "max_cpu": 2,
                "max_ram": "1GiB",
                "max_storage": "10GB",
            }
        },
    )

    name: str = Field(..., min_length=1, max_length=63, description="Project name")
    host: str = Field(..., description="Target Cluster")
    description: Optional[str] = Field(None, description="Project description")
    config: Optional[Dict[str, str]] = Field(
        default_factory=dict,
        description="Project configuration (for example, features.images and features.profiles)"
    )
    max_cpu: int = Field(..., ge=1, description="Maximum vCPU allocation")
    max_ram: str = Field(..., min_length=1, description="Maximum Memory (for example, '2GiB' or '512MiB')")
    max_storage: str = Field(..., min_length=1, description="Maximum Storage (for example, '10GB' or '500MB')")

class ProjectCreateResponse(BaseModel):
    """Response after project creation."""
    success: bool
    message: str
    project: Optional[ProjectInfo] = None


class ProjectUpdateRequest(BaseModel):
    """Request body for updating a project."""
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        json_schema_extra={
            "example": {
                "description": "Updated description",
                "max_cpu": 4,
                "max_ram": "2GiB",
                "max_storage": "20GB",
            }
        },
    )

    description: Optional[str] = Field(None, description="Project description")
    max_cpu: Optional[int] = Field(None, ge=0, description="Maximum vCPU allocation (0 = unlimited/clear limit)")
    max_ram: Optional[str] = Field(None, description="Maximum Memory (for example, '2GiB' or '512MiB'; '0' clears the limit)")
    max_storage: Optional[str] = Field(None, description="Maximum Storage (for example, '10GB' or '500MB'; '0' clears the limit)")

class ProjectUpdateResponse(BaseModel):
    """Response after project update."""
    success: bool
    message: str
    project: Optional[ProjectInfo] = None


# ========== Geo Location Models ==========

class GeoLocation(BaseModel):
    """Geographic location information for a registered Cluster.

    Also the shape stored locations are read back into, so it carries no constraint an older
    stored location could fail. GeoLocationInput checks input.
    """
    region_id: str = Field(..., description="Region identifier (for example, 'id-3174' for Kota Administrasi Jakarta Selatan or 'c-sg' for Singapore). An id made of 'c-' and a lowercase ISO code stands for that whole country.")
    region_name: str = Field(..., description="Region display name (for example, 'Jakarta')")
    country_code: str = Field(..., min_length=2, max_length=2, description="ISO 3166-1 alpha-2 country code")
    country_name: str = Field(..., description="Country name")
    city: str = Field(..., description="Place name: the seat of an Indonesian kabupaten or kota, or the country name for a whole-country region")
    latitude: float = Field(..., ge=-90, le=90, description="Latitude of the map point. For a whole-country region this is a representative point inside the country, not the site.")
    longitude: float = Field(..., ge=-180, le=180, description="Longitude of the map point. For a whole-country region this is a representative point inside the country, not the site.")
    timezone: str = Field(..., description="Timezone (for example, 'Asia/Jakarta')")
    continent: str = Field(..., description="Continent code (for example, 'AS', 'EU', or 'NA')")
    facility_name: Optional[str] = Field(None, description="Data center or facility name (for example, 'Main Data Center')")
    facility_provider: Optional[str] = Field(None, description="Facility provider/operator (for example, 'Acme Corporation')")
    province: Optional[str] = Field(None, description="Indonesian province, for a kabupaten or kota region")
    admin_code: Optional[str] = Field(None, description="Kepmendagri administrative code (for example, '31.74')")
    official_name: Optional[str] = Field(None, description="Full Kepmendagri name (for example, 'Kota Administrasi Jakarta Selatan'); region_name is the short form")


# important: free text from a client reaches the logs, the integrator's storefront and an
# operator's terminal (the region backfill prints stored names). A control character has no place
# in a place name, and a newline or an escape sequence in one forges a log line or terminal output.
NO_CONTROL_CHARACTERS = r"^[^\x00-\x1f\x7f-\x9f]*$"


class GeoLocationInput(GeoLocation):
    """A location as a client submits it.

    A region id from the bundled catalogue is resolved server-side, so its stored name and
    coordinates always come from the verified catalogue, never from the request.
    """
    region_id: str = Field(..., max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
                           description="Region identifier from the region catalogue, or a client-defined one")
    region_name: str = Field(..., min_length=1, max_length=200, pattern=NO_CONTROL_CHARACTERS, description="Region display name")
    country_code: str = Field(..., pattern=r"^[A-Z]{2}$", description="ISO 3166-1 alpha-2 country code")
    country_name: str = Field(..., min_length=1, max_length=100, pattern=NO_CONTROL_CHARACTERS, description="Country name")
    city: str = Field(..., min_length=1, max_length=200, pattern=NO_CONTROL_CHARACTERS,
                      description="Place name; replaced by the catalogue's own for a catalogue region id")
    timezone: str = Field(..., min_length=1, max_length=64, pattern=NO_CONTROL_CHARACTERS,
                          description="IANA time zone (for example, 'Asia/Jakarta')")
    continent: str = Field(..., pattern=r"^[A-Z]{2}$", description="Continent code (for example, 'AS', 'EU', or 'NA')")
    facility_name: Optional[str] = Field(None, max_length=200, pattern=NO_CONTROL_CHARACTERS, description="Data center or facility name")
    facility_provider: Optional[str] = Field(None, max_length=200, pattern=NO_CONTROL_CHARACTERS, description="Facility provider/operator")
    province: Optional[str] = Field(None, max_length=100, pattern=NO_CONTROL_CHARACTERS,
                                    description="Indonesian province, for a kabupaten or kota region")
    admin_code: Optional[str] = Field(None, pattern=r"^\d{2}(\.\d{2})?$", description="Kepmendagri administrative code")
    official_name: Optional[str] = Field(None, max_length=200, pattern=NO_CONTROL_CHARACTERS, description="Full Kepmendagri name")


class CertificateLifetime(str, Enum):
    """How long a cluster's client certificate lasts (services/lxd_certs/lifetime.py).

    `default` is the deployment's VAULT_CERT_TTL; `longest` runs until the issuing CA expires. The
    periods are CertificateTTLOption's, so a renewal request written for it still validates.
    """
    DEFAULT = "default"
    ONE_MONTH = "720h"
    TWO_MONTHS = "1440h"
    THREE_MONTHS = "2160h"
    FOUR_MONTHS = "2880h"
    FIVE_MONTHS = "3600h"
    SIX_MONTHS = "4320h"
    ONE_YEAR = "8760h"
    LONGEST = "longest"


def cluster_endpoint(v: str) -> str:
    """A cluster endpoint someone typed: checked as a URL, and normalized."""
    v = v.strip()
    if re.search(r'[,\s<>{}|\\^`]', v):
        raise ValueError("Endpoint contains invalid characters (commas, spaces, etc.)")
    parsed = urlparse(v)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Endpoint must use http:// or https:// scheme")
    if not parsed.hostname:
        raise ValueError("Endpoint must include a valid hostname or IP address")
    if not re.match(r'^[a-zA-Z0-9.\-]+$', parsed.hostname):
        raise ValueError("Endpoint hostname contains invalid characters")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("Port must be between 1 and 65535") from None
    ip_match = re.match(r'^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$', parsed.hostname)
    if ip_match:
        octets = [int(ip_match.group(i)) for i in range(1, 5)]
        if any(o > 255 for o in octets):
            raise ValueError("IP address octets must be between 0 and 255")
        if not port:
            raise ValueError("Port is required when using an IP address")
    risk = typed_endpoint_risk(v)
    if risk:
        raise ValueError(risk)
    # important: a trailing slash here becomes "//1.0/instances" downstream, which LXD
    # answers 404 instead of the 403 that means "not trusted yet". Normalize at the
    # boundary so nothing stored can carry the fault.
    return normalize_endpoint(v)


CLUSTER_ID_MAX = 63
CLUSTER_ID_PATTERN = r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$"


class ClusterRegisterRequest(BaseModel):
    """Request to register a new LXD cluster."""
    cluster_id: str = Field(..., min_length=1, max_length=CLUSTER_ID_MAX,
        # important: the id is interpolated into Vault paths and into a Redis glob,
        # so "*" here would wipe every org's cached cluster-member list.
        pattern=CLUSTER_ID_PATTERN, description="Unique cluster identifier")
    display_name: str = Field(..., min_length=1, description="Human-readable display name for the Cluster")
    endpoint: str = Field(..., min_length=1, description="LXD API endpoint (for example, https://192.0.2.10:8443)")
    zone: Optional[str] = Field(None, description="Geographical or logical zone (legacy, use location instead)")
    merchant_id: Optional[str] = Field(None, description="Merchant/organization identifier")
    location: Optional[GeoLocationInput] = Field(None, description="Geographic location information")
    certificate_lifetime: CertificateLifetime = Field(
        CertificateLifetime.DEFAULT,
        description="How long the client certificate lasts; default is the deployment's VAULT_CERT_TTL",
    )
    same_server_confirmed: bool = Field(
        False,
        description="Register a server that looks like one already registered. Only an Administrator may",
    )
    organization_id: Optional[int] = Field(
        None,
        description=(
            "Organization the cluster belongs to, one of GET /clusters/registration-organizations. When neither "
            "this nor own_name is sent, that list's default applies, and 409 answers when it has none"
        ),
    )
    own_name: bool = Field(
        False, description="Register the cluster under your own name, in no organization. It stays there until you move it",
    )

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, v: str) -> str:
        return cluster_endpoint(v)

    @model_validator(mode="after")
    def one_place(self) -> "ClusterRegisterRequest":
        if self.own_name and self.organization_id is not None:
            raise ValueError("Send organization_id or own_name, not both")
        return self

    class Config:
        json_schema_extra = {
            "example": {
                "cluster_id": "node-jkt-01",
                "display_name": "Jakarta DC1 Node",
                "endpoint": "https://192.0.2.10:8443",
                "zone": "Jakarta-DC1",
                "location": {
                    "region_id": "us-east-dc1",
                    "region_name": "US East - Virginia",
                    "country_code": "US",
                    "country_name": "United States",
                    "city": "Ashburn, Virginia",
                    "latitude": 39.0438,
                    "longitude": -77.4874,
                    "timezone": "America/New_York",
                    "continent": "NA",
                    "facility_name": "Main Data Center",
                    "facility_provider": "Acme Corporation"
                }
            }
        }


class ClusterInfo(BaseModel):
    """Complete cluster information."""
    cluster_id: str = Field(..., description="Unique cluster identifier")
    display_name: str = Field(..., description="Human-readable display name")
    endpoint: Optional[str] = Field(None, description="LXD API endpoint; null for Tenant callers")
    zone: Optional[str] = Field(None, description="Zone/location (legacy)")
    cluster_type: Optional[str] = Field(None, description="Hypervisor family (auto-detected after authentication)")
    clustered: Optional[bool] = Field(
        None,
        description=(
            "Whether the hypervisor reports itself as part of a cluster. None means not "
            "determined yet, which is the case until the certificate is trusted."
        ),
    )
    merchant_id: Optional[str] = Field(None, description="Merchant ID")
    status: ClusterStatus = Field(..., description="Current connection status")
    has_certificate: bool = Field(False, description="Whether certificate is configured")
    location: Optional[GeoLocation] = Field(None, description="Geographic location information")
    certificate_common_name: Optional[str] = Field(None, description="Certificate CN")
    created_at: Optional[datetime] = Field(None, description="Registration timestamp")
    last_checked: Optional[datetime] = Field(None, description="Last status check")
    error_message: Optional[str] = Field(None, description="Error details if status is ERROR")


class ClusterLocationUpdateRequest(BaseModel):
    """Request to update cluster location."""
    location: GeoLocationInput = Field(..., description="New geographic location information")


class ClusterLocationUpdateResponse(BaseModel):
    """Response after updating cluster location."""
    success: bool = Field(..., description="Whether the update was successful")
    message: str = Field(..., description="Status message")
    cluster_id: str = Field(..., description="Cluster identifier")
    location: GeoLocation = Field(..., description="Updated location information")


class ClusterRegisterResponse(BaseModel):
    """Response after cluster registration."""
    success: bool = Field(..., description="Whether registration succeeded")
    certificate: Optional[str] = Field(None, description="Generated certificate for copy-paste (PEM format)")
    message: str = Field(..., description="Status message")
    cluster_id: str = Field(..., description="Cluster identifier")
    status: ClusterStatus = Field(..., description="Current cluster status")
    certificate_generated: bool = Field(False, description="Whether certificate was generated")
    trust_added: bool = Field(False, description="Whether trust was added to LXD")
    cluster_type: Optional[str] = Field(None, description="Auto-detected hypervisor type (LXD, MicroCloud, or Incus)")
    # Regenerate issues a pending certificate; Verify (POST /certificates/verify) activates it.
    pending_cert_id: Optional[str] = Field(None, description="Pending certificate to verify, after a regenerate")
    cli_command: Optional[str] = Field(None, description="Command that adds the new certificate to trust")
    identity_name: Optional[str] = Field(None, description="Trust entry name the command uses")
    fingerprint: Optional[str] = Field(None, description="LXD fingerprint of the new certificate")
    previous_fingerprint: Optional[str] = Field(None, description="LXD fingerprint of the certificate still active")
    certificate_lifetime: Optional[CertificateLifetime] = Field(None, description="The lifetime the certificate was issued for")
    certificate_expires_at: Optional[datetime] = Field(None, description="When the issued certificate expires, read from it")
    lifetime_shortened: bool = Field(False, description="Vault issued a shorter certificate than the lifetime asked for")
    # Registration only.
    organization_id: Optional[int] = Field(None, description="Organization the cluster belongs to, after a registration")
    organization_name: Optional[str] = Field(None, description="Name of that organization")
    own_name: bool = Field(False, description="The cluster is registered under the caller's own name")


class RegistrationPlace(BaseModel):
    """An organization a cluster can be registered into, or the caller's own name when both are null."""
    organization_id: Optional[int] = None
    name: Optional[str] = None
    runs: bool = Field(False, description="The caller runs it, so they keep deciding about the cluster")
    added_by: Optional[str] = Field(None, description="Who added the caller, when they did not create it")


class RegistrationOrganizations(BaseModel):
    default: Optional[RegistrationPlace] = Field(
        ..., description="Where the cluster goes when the request names nothing; null when the caller has to say"
    )
    options: List[RegistrationPlace]


class CertificateRegenerateRequest(BaseModel):
    """Optional body of POST /clusters/{id}/regenerate-cert."""
    certificate_lifetime: Optional[CertificateLifetime] = Field(
        None, description="How long the new certificate lasts; absent keeps the cluster's last choice",
    )


class ClusterAuthCheckRequest(BaseModel):
    """Request to check cluster authentication."""
    cluster_id: str = Field(..., description="Cluster identifier to check")


class ClusterAuthCheckResponse(BaseModel):
    """Response from authentication check."""
    cluster_id: str = Field(..., description="Cluster identifier")
    connected: bool = Field(..., description="Whether connection succeeded")
    authenticated: bool = Field(..., description="Whether authentication succeeded")
    status: ClusterStatus = Field(..., description="Current status")
    message: str = Field(..., description="Status message")
    server_info: Optional[Dict[str, Any]] = Field(None, description="LXD server information if connected")
    cluster_type: Optional[str] = Field(None, description="Auto-detected hypervisor family (LXD, MicroCloud, Incus) - updated after authenticated detection")
    clustered: Optional[bool] = Field(None, description="Whether the hypervisor reports itself as clustered, read from the authenticated payload")


class ClusterListResponse(BaseModel):
    """Response for listing all clusters."""
    clusters: List[ClusterInfo] = Field(..., description="List of registered clusters")
    total: int = Field(..., description="Total number of clusters")
    late_nodes: List[str] = Field(
        default_factory=list,
        description=(
            "Clusters whose status check is still running. Their rows carry the registered name "
            "and address; a later answer carries their status."
        ),
    )
    collected_at: Optional[datetime] = Field(
        None,
        description="When this list was read. A cached answer keeps the time of its read. None means unknown.",
    )


class ClusterDeleteResponse(BaseModel):
    """Response after cluster deletion."""
    success: bool = Field(..., description="Whether deletion succeeded")
    message: str = Field(..., description="Status message")
    cluster_id: str = Field(..., description="Deleted cluster identifier")
    manual_trust_commands: List[str] = Field(
        default_factory=list,
        description="Trust entries the dashboard could not remove from the cluster, as CLI lines",
    )
    trust_cleanup_complete: bool = Field(
        True,
        description="False when the dashboard could not prove its own trust entries removed from the cluster",
    )


# ========== Certificate Management Models ==========

class CertificateStatus(str, Enum):
    """Certificate validity status."""
    VALID = "valid"
    EXPIRING = "expiring"  # Within warning threshold
    EXPIRED = "expired"
    UNKNOWN = "unknown"
    PENDING_RENEWAL = "pending_renewal"  # New cert generated, awaiting verification


class CertificateTTLOption(str, Enum):
    """Available TTL options for certificate generation."""
    ONE_MONTH = "720h"      # 30 days
    TWO_MONTHS = "1440h"    # 60 days
    THREE_MONTHS = "2160h"  # 90 days
    FOUR_MONTHS = "2880h"   # 120 days
    FIVE_MONTHS = "3600h"   # 150 days
    SIX_MONTHS = "4320h"    # 180 days
    ONE_YEAR = "8760h"      # 365 days


class CertificateLifetimeOption(BaseModel):
    value: CertificateLifetime
    label: str
    # When a certificate issued now would expire: the CA's end for `longest`, now plus the period
    # otherwise. Vault decides the real date; the response to the write reports it.
    expires_at: Optional[datetime] = None
    available: bool = True
    reason: Optional[str] = None


class CertificateLifetimeOptions(BaseModel):
    default: CertificateLifetime = CertificateLifetime.DEFAULT
    options: List[CertificateLifetimeOption]


class CertificateInfo(BaseModel):
    """Certificate information with expiry details."""
    cluster_id: str = Field(..., description="Cluster identifier")
    common_name: Optional[str] = Field(None, description="Certificate Common Name")
    endpoint: Optional[str] = Field(None, description="Cluster endpoint address")
    issuer: Optional[str] = Field(None, description="Certificate Issuer (CA)")
    issued_at: Optional[datetime] = Field(None, description="Certificate issue date")
    expires_at: Optional[datetime] = Field(None, description="Certificate expiry date")
    days_until_expiry: Optional[int] = Field(None, description="Days until certificate expires")
    status: CertificateStatus = Field(CertificateStatus.UNKNOWN, description="Certificate status")
    fingerprint: Optional[str] = Field(
        None, description="LXD fingerprint: lowercase sha256 hex of the DER, as `lxc config trust list` prints it"
    )
    has_pending_renewal: bool = Field(False, description="Whether there's a pending renewal")
    serial_number: Optional[str] = Field(None, description="Certificate serial number")
    pending_fingerprint: Optional[str] = Field(None, description="LXD fingerprint of the pending certificate")
    superseded: List[SupersededTrust] = Field(
        default_factory=list, description="Trust entries of certificates this dashboard replaced"
    )
    cluster_type: Optional[str] = Field(
        None, description="Registered hypervisor type (LXD, MicroCloud, Incus); null until the first trusted read"
    )
    # The lifetime this certificate was issued for, so regenerate and renew can offer it again; None
    # for one issued before the choice existed.
    lifetime: Optional[CertificateLifetime] = Field(None, description="Lifetime the certificate was issued for")


class CertificateListResponse(BaseModel):
    """Response for listing all certificate statuses."""
    certificates: List[CertificateInfo] = Field(..., description="List of certificate info")
    total: int = Field(..., description="Total certificates")
    expiring_count: int = Field(0, description="Certificates expiring soon")
    expired_count: int = Field(0, description="Expired certificates")


class CertificateRenewalRequest(BaseModel):
    """Request to initiate certificate renewal."""
    cluster_id: str = Field(..., description="Cluster identifier")
    # Optional so the service can tell an absent choice, which keeps the cluster's last one, from
    # a chosen one. The six months it meant before still applies to a cluster with no stored choice.
    ttl: Optional[CertificateLifetime] = Field(
        None,
        description="Certificate validity period; absent keeps the cluster's last choice, else six months",
    )
    trust_password: Optional[str] = Field(
        None,
        description="LXD trust password (required if current cert is expired)"
    )


class CertificateRenewalResponse(BaseModel):
    """Response from certificate renewal initiation."""
    success: bool = Field(..., description="Whether renewal was successful")
    message: str = Field(..., description="Status message")
    cluster_id: str = Field(..., description="Cluster identifier")
    auto_renewed: bool = Field(False, description="True if cert was auto-added to trust")
    requires_manual_trust: bool = Field(False, description="True if manual CLI trust is needed")
    certificate: Optional[str] = Field(None, description="New certificate PEM (for manual trust)")
    cli_command: Optional[str] = Field(None, description="CLI command for manual trust")
    pending_cert_id: Optional[str] = Field(None, description="ID for pending verification")
    fingerprint: Optional[str] = Field(None, description="LXD fingerprint of the new certificate")
    previous_fingerprint: Optional[str] = Field(None, description="LXD fingerprint it replaces")
    certificate_lifetime: Optional[CertificateLifetime] = Field(None, description="The lifetime the certificate was issued for")
    certificate_expires_at: Optional[datetime] = Field(None, description="When the issued certificate expires, read from it")
    lifetime_shortened: bool = Field(False, description="Vault issued a shorter certificate than the lifetime asked for")


class CertificateVerifyRequest(BaseModel):
    """Request to verify pending certificate renewal."""
    cluster_id: str = Field(..., description="Cluster identifier")
    pending_cert_id: Optional[str] = Field(None, description="Pending certificate ID")


class CertificateVerifyResponse(BaseModel):
    """Response from certificate verification."""
    success: bool = Field(..., description="Whether verification succeeded")
    message: str = Field(..., description="Status message")
    cluster_id: str = Field(..., description="Cluster identifier")
    verified: bool = Field(False, description="Whether new cert is trusted")
    activated: bool = Field(False, description="Whether new cert replaced old cert")
    fingerprint: Optional[str] = Field(None, description="LXD fingerprint of the pending certificate")
    previous_fingerprint: Optional[str] = Field(None, description="LXD fingerprint it replaced")


class CertificateWarning(BaseModel):
    """Warning for certificate issues."""
    cluster_id: str = Field(..., description="Cluster identifier")
    display_name: str = Field(..., description="Cluster display name")
    warning_type: str = Field(..., description="Type: cert_expiring, cert_expired, node_offline")
    severity: str = Field(..., description="Severity: critical, warning, info")
    message: str = Field(..., description="Warning message")
    days_until_expiry: Optional[int] = Field(None, description="Days until expiry")
    expires_at: Optional[datetime] = Field(None, description="Expiry date")
    endpoint: Optional[str] = Field(None, description="Cluster endpoint")


class SystemWarningsResponse(BaseModel):
    """Response containing all system warnings including certificate issues."""
    total: int = Field(..., description="Total warnings")
    critical: int = Field(0, description="Critical warnings count")
    warning: int = Field(0, description="Warning level count")
    info: int = Field(0, description="Info level count")
    certificate_warnings: List[CertificateWarning] = Field(
        default_factory=list,
        description="Certificate-related warnings"
    )
    node_warnings: List[CertificateWarning] = Field(
        default_factory=list,
        description="Node connectivity warnings"
    )


# ========== Monitoring Dashboard Models ==========

class ClusterMonitoringMetrics(BaseModel):
    """Monitoring metrics for a single registered Cluster."""
    node_name: str = Field(..., description="Registered Cluster identifier")
    node_type: Optional[str] = Field("lxd", description="Cluster implementation type (lxd or microcloud)")
    is_online: bool = Field(..., description="Whether the Cluster is online")
    cluster_status: Optional[str] = Field(None, description="Cluster status, a ClusterStatus value. This endpoint derives it from a reachability probe, so it emits online, not_authorized or offline; pending and error are reserved for the registration flow")
    status_message: Optional[str] = Field(None, description="Status message for troubleshooting")
    collection_timed_out: bool = Field(
        False,
        description=(
            "True when this collection ran out of time reading the Cluster's status or its "
            "instance list. Its figures are then partial for this collection only; the Cluster is "
            "never cached as offline for it"
        ),
    )

    cpu_total: Optional[int] = Field(0, description="Hardware threads")
    cpu_used: Optional[int] = Field(0, description="vCPUs allocated to running instances; may exceed cpu_total")
    cpu_usage_percent: Optional[float] = Field(0.0, description="Allocation as a percentage of threads; above 100 the Cluster is over-committed")
    cpu_allocated: Optional[int] = Field(0, description="Same figure as cpu_used, named for what it is")
    cpu_allocation_ratio: Optional[float] = Field(0.0, description="cpu_allocated / cpu_total")
    cpu_overcommitted: Optional[bool] = Field(False, description="True when cpu_allocated exceeds cpu_total")
    cpu_busy_threads: Optional[float] = Field(
        None,
        description=(
            "Hardware threads kept busy by this Cluster's running instances over the last "
            "sample window; None until a reading is available"
        ),
    )
    cpu_busy_percent: Optional[float] = Field(
        None, description="cpu_busy_threads as a percentage of cpu_total"
    )
    cpu_status: Literal["ready", "calculating", "unavailable"] = Field(
        "unavailable",
        description="Whether cpu_busy_threads is a reading, waits for a second sample, or is not reported",
    )
    cpu_reporting_instances: int = Field(
        0, description="Running instances whose CPU reading went into cpu_busy_threads"
    )

    memory_total_bytes: Optional[int] = Field(0, description="Total memory in bytes")
    memory_used_bytes: Optional[int] = Field(0, description="Used memory in bytes")
    memory_usage_percent: Optional[float] = Field(
        None, description="Memory usage percentage; None when the Cluster reported no memory total, as an offline one never does"
    )

    storage_total_bytes: Optional[int] = Field(0, description="Total storage in bytes")
    storage_used_bytes: Optional[int] = Field(0, description="Used storage in bytes")
    storage_usage_percent: Optional[float] = Field(
        None, description="Storage usage percentage; None when the Cluster reported no storage total"
    )

    gpu_total: Optional[int] = Field(0, description="Compute GPUs on this Cluster")
    gpu_used: Optional[int] = Field(0, description="Compute GPUs allocated to running instances")
    gpu_available: Optional[int] = Field(0, description="Compute GPUs free on this Cluster")
    gpu_cards_total: Optional[int] = Field(0, description="Total DRM/GPU cards detected (incl. display controllers)")
    gpu_integrated_total: Optional[int] = Field(0, description="Integrated graphics cards: attachable, not capacity")
    gpu_display_total: Optional[int] = Field(0, description="Display-only controllers detected, for example a server's onboard VGA")
    gpu_models: List[str] = Field(default_factory=list, description="Models of the compute GPUs")
    gpu_utilization_supported: Optional[bool] = Field(False, description="LXD reports allocation only; there is no GPU telemetry")

    instance_count: int = Field(0, description="Total instances on this Cluster")
    running_instances: int = Field(0, description="Running instances on this Cluster")
    container_count: int = Field(0, description="Containers on this Cluster")
    vm_count: int = Field(0, description="Virtual machines on this Cluster")


class InstanceMonitoringSummary(BaseModel):
    """Summary metrics for an instance (for top consumers list)."""
    name: str = Field(..., description="Instance name")
    host: str = Field(..., description="Registered Cluster identifier")
    project: str = Field("default", description="Project name")
    type: str = Field("container", description="Instance type")
    status: str = Field(..., description="Instance status")
    cpu_usage: Optional[float] = Field(
        None,
        description="Busy share of the instance's effective vCPUs, 0 to 100; None until cpu_status is ready",
    )
    cpu_status: Literal["ready", "calculating", "unavailable"] = Field(
        "unavailable", description="Whether the CPU figures are a reading yet"
    )
    cpu_busy_vcpus: Optional[float] = Field(
        None, description="vCPU-seconds used per second over the sample window"
    )
    cpu_vcpus: Optional[int] = Field(None, description="vCPUs cpu_usage is measured against")
    memory_usage_bytes: int = Field(
        0,
        description=(
            "Memory in use in bytes. Includes reclaimable page cache unless memory_includes_cache "
            "is false"
        ),
    )
    memory_includes_cache: bool = Field(
        True,
        description=(
            "False when memory_usage_bytes comes from the instance's metrics and leaves out the "
            "page cache the guest can reclaim; true when it is the state read's figure"
        ),
    )
    memory_limit_bytes: int = Field(0, description="Memory limit in bytes")
    # False means cpu_vcpus and memory_limit_bytes are the host's size, not a limit; None means
    # not known.
    cpu_limit_set: Optional[bool] = Field(None, description="Whether limits.cpu caps this instance")
    memory_limit_set: Optional[bool] = Field(None, description="Whether limits.memory caps this instance")
    disk_usage_bytes: int = Field(0, description="Total disk usage in bytes")
    network_rx_bytes: int = Field(0, description="Network bytes received since the instance started")
    network_tx_bytes: int = Field(0, description="Network bytes sent since the instance started")
    network_rx_bytes_per_sec: Optional[float] = Field(
        None, description="Receive rate over the sample window, in bytes per second"
    )
    network_tx_bytes_per_sec: Optional[float] = Field(
        None, description="Transmit rate over the sample window, in bytes per second"
    )


class StoragePoolMetrics(BaseModel):
    """Metrics for a storage pool."""
    name: str = Field(..., description="Pool name")
    node: str = Field(..., description="Registered cluster this pool was read through")
    # On a clustered host `node` is the cluster, not the machine holding the disk. `members`
    # names where the bytes are and `scope` says whether the row was counted once for the whole
    # cluster or summed per member.
    members: List[str] = Field(default_factory=list, description="Cluster members this pool was read from. A standalone host lists one entry, its own registered name")
    scope: Optional[str] = Field(None, description="'shared' when one backing store serves every member and the row is counted once, 'local' when per-member pools were summed. A standalone host reports 'local' for a local driver, its one member being itself")
    driver: str = Field(..., description="Storage driver")
    total_bytes: int = Field(0, description="Total space in bytes")
    used_bytes: int = Field(0, description="Used space in bytes")
    available_bytes: int = Field(0, description="Available space in bytes")
    usage_percent: float = Field(0.0, description="Usage percentage")


class WarningsSummary(BaseModel):
    """Summary of warnings/alerts."""
    total: int = Field(0, description="Total warnings count")
    critical: int = Field(0, description="Critical warnings count")
    warning: int = Field(0, description="Warning level count")
    info: int = Field(0, description="Info level count")


class MetricsHistoryPoint(BaseModel):
    """Single point in metrics history for graphing."""
    timestamp: datetime = Field(..., description="Data point timestamp")
    cpu_usage_percent: Optional[float] = Field(
        None,
        description=(
            "Busy share of the hardware threads behind the instances that reported, or None when "
            "no reading was available at this time"
        ),
    )
    memory_usage_percent: float = Field(
        0.0,
        description=(
            "Host memory in use at this time, the dashboard gauge's figure. Points written before "
            "it carried the running instances' memory, page cache included"
        ),
    )
    storage_usage_percent: float = Field(0.0, description="Storage usage at this time")
    network_rx_bytes: int = Field(0, description="Legacy cumulative receive counter; 0 on points that carry rates")
    network_tx_bytes: int = Field(0, description="Legacy cumulative transmit counter; 0 on points that carry rates")
    network_rx_bytes_per_sec: Optional[float] = Field(
        None, description="Fleet receive rate at this time, in bytes per second"
    )
    network_tx_bytes_per_sec: Optional[float] = Field(
        None, description="Fleet transmit rate at this time, in bytes per second"
    )
    disk_io_bytes: int = Field(0, description="Disk I/O at this time")
    running_instances: int = Field(0, description="Running instances at this time")
    nodes: Optional[Dict[str, Any]] = Field(default=None, description="Per-Cluster metrics breakdown")


class MonitoringDashboardResponse(BaseModel):
    """Complete monitoring dashboard response."""
    timestamp: datetime = Field(..., description="Response timestamp")
    
    total_nodes: int = Field(0, description="Total registered Clusters")
    online_nodes: int = Field(0, description="Online Cluster count")
    inactive_nodes: int = Field(0, description="Inactive Cluster count")
    clusters_reporting: Optional[int] = Field(
        None,
        description=(
            "Clusters in the caller's scope whose capacity went into the resource totals. Zero "
            "means no figure below is a reading. None on a body cached by an older release"
        ),
    )
    clusters_total: Optional[int] = Field(
        None, description="Clusters in the caller's scope, reporting or not. None on a body cached by an older release"
    )
    
    total_instances: int = Field(0, description="Total instances")
    running_instances: int = Field(0, description="Running instances")
    stopped_instances: int = Field(0, description="Stopped instances")
    other_instances: int = Field(0, description="Other status instances")
    container_count: int = Field(0, description="Container count")
    vm_count: int = Field(0, description="Virtual machine count")
    
    total_cpu: Optional[int] = Field(0, description="Total hardware threads across all Clusters")
    used_cpu: Optional[int] = Field(0, description="vCPUs allocated across all Clusters")
    cpu_usage_percent: Optional[float] = Field(0.0, description="CPU allocation percentage")
    
    # CPU utilisation, from the instances' own counters.
    realtime_cpu_percent: Optional[float] = Field(
        0.0, description="Deprecated alias of cpu_busy_percent, 0.0 while it is None"
    )
    cpu_busy_threads: Optional[float] = Field(
        None, description="Hardware threads kept busy by running instances, across reporting Clusters"
    )
    cpu_busy_percent: Optional[float] = Field(
        None, description="cpu_busy_threads as a percentage of the reporting Clusters' hardware threads"
    )
    cpu_status: Literal["ready", "calculating", "unavailable"] = Field(
        "unavailable", description="Whether cpu_busy_threads is a reading yet"
    )
    cpu_reporting_instances: int = Field(
        0, description="Running instances whose CPU reading went into cpu_busy_threads"
    )
    cpu_reporting_threads: Optional[int] = Field(
        0, description="Hardware threads of the Clusters that reported: the cpu_busy_percent denominator"
    )
    
    total_memory_bytes: Optional[int] = Field(0, description="Total memory across all Clusters")
    used_memory_bytes: Optional[int] = Field(0, description="Used memory bytes")
    memory_usage_percent: Optional[float] = Field(
        None, description="Overall memory usage percentage; None when no Cluster reported a memory total"
    )
    
    realtime_memory_bytes: Optional[int] = Field(
        0,
        description=(
            "Deprecated: the sum of running instances' memory figures, cache included where the "
            "metrics did not answer. Use used_memory_bytes"
        ),
    )
    realtime_memory_percent: Optional[float] = Field(
        0.0, description="Deprecated: realtime_memory_bytes over total memory. Use memory_usage_percent"
    )
    
    total_storage_bytes: Optional[int] = Field(0, description="Total storage across all Clusters")
    used_storage_bytes: Optional[int] = Field(0, description="Used storage bytes")
    storage_usage_percent: Optional[float] = Field(
        None, description="Overall storage usage percentage; None when no Cluster reported a storage total"
    )
    
    total_gpu: Optional[int] = Field(0, description="Total compute GPUs across connected Clusters")
    total_gpu_cards: Optional[int] = Field(0, description="Total DRM/GPU cards detected (incl. display controllers)")
    total_gpu_display_cards: Optional[int] = Field(0, description="Display-only controllers among total_gpu_cards, for example a server's onboard VGA")
    total_gpu_integrated_cards: Optional[int] = Field(0, description="Integrated graphics among total_gpu_cards: attachable, not capacity")
    used_gpu: Optional[int] = Field(0, description="Used GPUs")
    
    nodes: List[ClusterMonitoringMetrics] = Field(default_factory=list, description="Per-Cluster metrics")
    
    storage_pools: List[StoragePoolMetrics] = Field(default_factory=list, description="Storage pool details")
    
    consumers: List[InstanceMonitoringSummary] = Field(
        default_factory=list,
        description=(
            "Running instances that lead any resource on their Cluster: CPU, memory, disk or "
            "network, 20 per resource per Cluster"
        ),
    )
    top_cpu_consumers: List[InstanceMonitoringSummary] = Field(default_factory=list, description="Deprecated: top 20 by busy vCPUs; use consumers")
    top_memory_consumers: List[InstanceMonitoringSummary] = Field(default_factory=list, description="Deprecated: top 20 by memory; use consumers")
    
    warnings: Optional[WarningsSummary] = Field(None, description="Warnings summary")
    
    collection_time_ms: float = Field(0, description="Time taken to collect metrics in ms")


# ============================================
# Tag System Schemas
# ============================================

class TagCategoryBase(BaseModel):
    """Base schema for tag category."""
    prefix: str = Field(..., min_length=2, max_length=10, description="Category prefix (for example, 'loc_' or 'vend_')")
    name: str = Field(..., min_length=1, max_length=50, description="Category display name")
    description: Optional[str] = Field(None, description="Category description")
    color: str = Field("#6b7280", description="Hex color for UI display")
    icon: str = Field("tag", description="Lucide icon name")
    sort_order: int = Field(0, description="Display order in UI")
    is_active: bool = Field(True, description="Whether category is active")


class TagCategoryCreate(TagCategoryBase):
    """Schema for creating a new tag category."""
    pass


class TagCategoryUpdate(BaseModel):
    """Schema for updating a tag category."""
    name: Optional[str] = Field(None, min_length=1, max_length=50)
    description: Optional[str] = None
    color: Optional[str] = None
    icon: Optional[str] = None
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def _keeps_a_name(cls, value: Optional[str]) -> str:
        if value is None:
            raise ValueError("A category needs a name. Leave it out to keep the present one.")
        return value


class TagCategoryResponse(TagCategoryBase):
    """Response schema for tag category."""
    id: int
    is_system: bool
    created_at: datetime
    updated_at: datetime
    tag_count: int = Field(0, description="Number of tags in this category")

    class Config:
        from_attributes = True


class TagBase(BaseModel):
    """Base schema for tag."""
    name: str = Field(..., min_length=1, max_length=100, description="Tag name (for example, 'loc_jakarta')")
    display_name: Optional[str] = Field(None, max_length=100, description="Human-readable name")
    description: Optional[str] = Field(None, description="Tag description")
    color: Optional[str] = Field(None, description="Override color (uses category color if not set)")


class TagCreate(TagBase):
    """Schema for creating a new tag."""
    category_id: Optional[int] = Field(None, description="Category ID (auto-detected from prefix if not set)")


class TagUpdate(BaseModel):
    """Schema for updating a tag."""
    display_name: Optional[str] = Field(None, max_length=100)
    description: Optional[str] = None
    color: Optional[str] = None
    category_id: Optional[int] = None


class TagResponse(TagBase):
    """Response schema for tag."""
    id: int
    category_id: Optional[int]
    category: Optional[TagCategoryResponse] = None
    is_system: bool
    usage_count: int
    created_by: Optional[str]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class TagAssignmentBase(BaseModel):
    """Base schema for tag assignment."""
    tag_name: str = Field(..., description="Tag name to assign")
    resource_type: str = Field(..., description="Resource type: node, project, instance")
    resource_id: str = Field(..., description="Resource identifier")
    resource_host: Optional[str] = Field(None, description="LXD host (for project/instance)")
    resource_project: Optional[str] = Field(None, description="LXD project (for instance)")


class TagAssignmentCreate(TagAssignmentBase):
    """Schema for creating a tag assignment."""
    pass


class TagAssignmentResponse(BaseModel):
    """Response schema for tag assignment."""
    id: int
    tag: TagResponse
    resource_type: str
    resource_id: str
    resource_host: Optional[str]
    resource_project: Optional[str]
    assigned_by: Optional[str]
    assigned_at: datetime

    class Config:
        from_attributes = True


class BulkTagAssignRequest(BaseModel):
    """Request for bulk tag operations."""
    tags: List[str] = Field(..., description="List of tag names to assign")
    resource_type: str = Field(..., description="Resource type: node, project, instance")
    resource_id: str = Field(..., description="Resource identifier")
    resource_host: Optional[str] = Field(None, description="LXD host")
    resource_project: Optional[str] = Field(None, description="LXD project")


class BulkTagAssignResponse(BaseModel):
    """Response for bulk tag operations."""
    success: bool
    message: str
    assigned_tags: List[str]
    failed_tags: List[str] = Field(default_factory=list)
    synced_to_lxd: bool = Field(False, description="Whether tags were synced to LXD")


class TagGrouped(BaseModel):
    """Grouped tags by category."""
    location: List[str] = Field(default_factory=list, description="Location tags (loc_*)")
    region: List[str] = Field(default_factory=list, description="Region tags (reg_*)")
    vendor: List[str] = Field(default_factory=list, description="Vendor tags (vend_*)")
    ownership: List[str] = Field(default_factory=list, description="Ownership tags (own_*)")
    environment: List[str] = Field(default_factory=list, description="Environment tags (env_*)")
    application: List[str] = Field(default_factory=list, description="Application tags (app_*)")
    sla: List[str] = Field(default_factory=list, description="SLA tags (sla_*)")
    cost_center: List[str] = Field(default_factory=list, description="Cost center tags (cost_*)")
    other: List[str] = Field(default_factory=list, description="Uncategorized tags")


class ResourceTagsResponse(BaseModel):
    """Response containing tags for a resource."""
    resource_type: str
    resource_id: str
    resource_host: Optional[str]
    resource_project: Optional[str]
    tags: List[str] = Field(default_factory=list, description="Raw tag list")
    grouped: TagGrouped = Field(default_factory=TagGrouped, description="Tags grouped by category")


class TagFilterRequest(BaseModel):
    """Request for filtering resources by tags."""
    tags: List[str] = Field(..., description="Tags to filter by")
    match_mode: str = Field("any", description="Match mode: 'any' or 'all'")
    resource_types: List[str] = Field(default_factory=list, description="Resource types to include")


class TagStatistics(BaseModel):
    """Statistics for a tag."""
    tag_name: str
    display_name: Optional[str]
    category: Optional[str]
    color: str
    node_count: int = 0
    project_count: int = 0
    instance_count: int = 0
    total_usage: int = 0


class TagListResponse(BaseModel):
    """Response for listing tags."""
    tags: List[TagResponse]
    total: int
    categories: List[TagCategoryResponse]


class TagStatsResponse(BaseModel):
    """Response for tag statistics."""
    total_tags: int
    total_assignments: int
    categories: List[TagCategoryResponse]
    top_tags: List[TagStatistics]
    tags_by_category: Dict[str, int]


# ========== Region/Geographic Models ==========

class ExtendedHardwareInfo(BaseModel):
    """Extended hardware information for regions summary."""
    cpu_total: int = Field(0, description="Total hardware threads")
    cpu_sockets: int = Field(0, description="Number of CPU sockets")
    cpu_architecture: str = Field("x86_64", description="CPU architecture")
    cpu_vendor: Optional[str] = Field(None, description="CPU vendor (Intel, AMD, Apple, ARM)")
    cpu_model: Optional[str] = Field(None, description="CPU model name")
    
    memory_total: int = Field(0, description="Total memory in bytes")
    memory_used: int = Field(0, description="Used memory in bytes")
    
    gpu_total: int = Field(0, description="Compute GPUs (sellable; excludes display-only DRM cards)")
    gpu_cards_total: int = Field(0, description="Total DRM/GPU cards detected (incl. display controllers)")
    gpu_integrated_total: int = Field(0, description="Integrated graphics cards: attachable, not capacity")
    gpu_vendors: List[str] = Field(default_factory=list, description="Vendors of the compute GPUs")
    gpu_models: List[str] = Field(default_factory=list, description="Models of the compute GPUs")
    
    storage_total: int = Field(0, description="Total storage in bytes")
    storage_used: int = Field(0, description="Used storage in bytes")
    storage_types: List[str] = Field(default_factory=list, description="Storage types (NVMe, SATA, SSD)")
    storage_drivers: List[str] = Field(default_factory=list, description="Storage drivers (zfs, btrfs, ceph)")
    
    network_interfaces: List[str] = Field(default_factory=list, description="Network interfaces")


class RegionNodeInfo(BaseModel):
    """Registered Cluster information within a region."""
    cluster_id: str
    display_name: str
    status: ClusterStatus
    node_type: Optional[str] = Field(None, description="Hypervisor family; None for a Tenant")
    hardware: Optional[ExtendedHardwareInfo] = Field(
        None,
        description="None when it was not read (offline or a failed read), and always for a "
        "Tenant: hardware inventory needs cluster:read",
    )


class RegionSummary(BaseModel):
    """Summary information for a geographic region."""
    region_id: str = Field(..., description="Region identifier")
    region_name: str = Field(..., description="Region display name")
    country_code: str = Field(..., description="ISO country code")
    country_name: str = Field(..., description="Country name")
    city: str = Field(..., description="Place name: the seat of an Indonesian kabupaten or kota, or the country name for a whole-country region")
    latitude: float = Field(..., description="Latitude of the map point; for a whole-country region, a representative point inside the country")
    longitude: float = Field(..., description="Longitude of the map point; for a whole-country region, a representative point inside the country")
    continent: str = Field(..., description="Continent code")
    province: Optional[str] = Field(None, description="Indonesian province, for a kabupaten or kota region")
    facility_name: Optional[str] = Field(None, description="Data center or facility name")
    facility_provider: Optional[str] = Field(None, description="Facility provider/operator")
    
    node_count: int = Field(0, description="Number of registered Clusters in this region")
    instance_count: int = Field(0, description="Total instances across all Clusters")
    instance_running: int = Field(0, description="Running instances")
    
    hardware: Optional[ExtendedHardwareInfo] = Field(
        None,
        description="Sum over the clusters whose hardware was read; None when none was, and "
        "always for a Tenant",
    )
    
    nodes: List[RegionNodeInfo] = Field(default_factory=list)


class RegionsOverviewResponse(BaseModel):
    """Response for regions overview with aggregated data."""
    regions: List[RegionSummary] = Field(default_factory=list)
    total_nodes: int = Field(0)
    total_instances: int = Field(0)
    # A Tenant gets None for the hardware totals; 0 would claim an empty fleet.
    total_cpu: Optional[int] = Field(0)
    total_memory: Optional[int] = Field(0)
    total_storage: Optional[int] = Field(0)
    total_gpu: Optional[int] = Field(0)
    total_gpu_cards: Optional[int] = Field(0)
    total_gpu_integrated: Optional[int] = Field(0)
    collected_at: Optional[datetime] = Field(None, description="When this sample was read off the cluster. None means unknown, which a client must not render as \"now\"")


class UserTagVisibilitySettings(BaseModel):
    """User's tag visibility settings."""
    visibility_mode: str = Field("all", description="Mode: 'all', 'whitelist', 'blacklist'")
    visible_categories: List[str] = Field(default_factory=list)
    visible_tags: List[str] = Field(default_factory=list)
    hidden_categories: List[str] = Field(default_factory=list)
    hidden_tags: List[str] = Field(default_factory=list)
    default_filter_tags: List[str] = Field(default_factory=list)


class UserTagVisibilityUpdate(BaseModel):
    """Request to update user tag visibility."""
    visibility_mode: Optional[str] = None
    visible_categories: Optional[List[str]] = None
    visible_tags: Optional[List[str]] = None
    hidden_categories: Optional[List[str]] = None
    hidden_tags: Optional[List[str]] = None
    default_filter_tags: Optional[List[str]] = None


class UserTagVisibilityResponse(UserTagVisibilitySettings):
    """Response for user tag visibility."""
    user_id: str
    updated_at: datetime

    class Config:
        from_attributes = True


# ========== Instance Snapshot Types ==========
# Operator snapshots, distinct from the metered snapshot product billed upstream. Everything this
# console creates carries the ops- prefix and an expiry; `acknowledge_billing_impact` is how an
# operator proceeds on an instance whose snapshots someone else is paying for.

class SnapshotInfo(BaseModel):
    name: str = Field(..., description="Snapshot name as LXD reports it, without the source prefix")
    source_name: str = Field(..., description="Instance the snapshot belongs to")
    created_at: Optional[str] = Field(None, description="RFC3339 creation time")
    expires_at: Optional[str] = Field(None, description="RFC3339 expiry, null when the snapshot never expires")
    stateful: Optional[bool] = Field(None, description="Whether guest memory was captured, which needs CRIU on the host")
    size: Optional[int] = Field(None, description="Size in bytes where the storage driver reports it")
    architecture: Optional[str] = Field(None, description="Instance architecture at capture time")
    operator_managed: bool = Field(False, description="True when Orcastra created it, identified by the ops- prefix")
    # important: declared so the flag the service stamps on every row survives the response
    # model. "Not measured" and "measured, none reported" render differently in the console.
    size_measured: Optional[bool] = Field(
        None,
        description="Whether the size was actually read from the cluster, as opposed to not measured",
    )
    # important: the console picks the gate for a destructive action from `origin` and degrades
    # closed when it is absent, so without it every row on the instance's snapshot tab is disabled.
    origin: Optional[str] = Field(
        None,
        description=(
            "Who made the snapshot: operator (this console), manual (taken outside it), "
            "upstream (the metered product's reserved namespaces)"
        ),
    )


class SnapshotListResponse(BaseModel):
    total: int = Field(..., description="Number of snapshots returned")
    items: List[SnapshotInfo] = Field(default_factory=list, description="The snapshots")
    policy: Dict[str, Any] = Field(default_factory=dict, description="The source's LXD-native schedule, read only")


class SnapshotCreateRequest(BaseModel):
    host: str = Field(..., description="Cluster the instance lives on")
    project: str = Field("default", description="LXD project the instance lives in")
    label: str = Field(..., min_length=1, max_length=48, description="Short human label, folded into the generated ops- name")
    # Mirrors DEFAULT_EXPIRY_DAYS and MAX_EXPIRY_DAYS in services/lxd/snapshots.py, the source of
    # truth. Not imported: this module loads early, and importing the LXD service package here
    # inverts the dependency. test_an_operator_snapshot_carries_its_own_expiry asserts they agree.
    expiry_days: int = Field(
        7,
        ge=1,
        le=7,
        description="Days until LXD prunes the snapshot",
    )
    stateful: bool = Field(False, description="Capture guest memory. Requires CRIU on the host and usually fails without it")
    reason: Optional[str] = Field(
        None,
        max_length=280,
        description="Why the snapshot is being taken. Required when the source carries an external snapshot schedule",
    )
    acknowledge_billing_impact: bool = Field(
        False,
        description="Proceed on a source whose snapshots are billed elsewhere. Requires a reason",
    )


class SnapshotActionResponse(BaseModel):
    success: bool = Field(..., description="Whether the action was accepted")
    instance_name: str = Field(..., description="The source instance")
    snapshot: str = Field(..., description="The snapshot acted on")
    operation_id: Optional[str] = Field(None, description="LXD operation id when the action is asynchronous")
    settled: bool = Field(
        True,
        description=(
            "Whether the cluster finished the action before this answered. False means it accepted "
            "the work and is still doing it; follow operation_id for the verdict"
        ),
    )
    message: str = Field(..., description="Operator-facing summary")


class SnapshotCreateResponse(SnapshotActionResponse):
    status: Literal["succeeded", "pending"] = Field(
        ...,
        description=(
            "Whether the snapshot is confirmed to exist or the cluster is still creating it"
        ),
    )

    @model_validator(mode="after")
    def require_operation_for_pending_snapshot(self):
        """A pending result must give the caller an operation it can correlate.

        A synchronous LXD response has no operation id but is already complete. A pending result
        without one could never be verified.
        """
        if self.status == "pending" and not self.operation_id:
            raise ValueError("operation_id is required when snapshot creation is pending")
        return self


class SnapshotRestoreRequest(BaseModel):
    host: str = Field(..., description="Cluster the instance lives on")
    project: str = Field("default", description="LXD project the instance lives in")
    confirm_name: str = Field(..., description="Must equal the instance name, echoed back by the caller")
    safety_snapshot: bool = Field(True, description="Take an automatic ops-pre- snapshot before restoring")
    reason: Optional[str] = Field(
        None,
        max_length=280,
        description="Why the restore is being done. Required when the source carries an external snapshot schedule",
    )
    acknowledge_billing_impact: bool = Field(
        False,
        description="Proceed on a source whose snapshots are billed elsewhere. Requires a reason",
    )
    confirm_snapshot: Optional[str] = Field(
        None,
        max_length=63,
        description="The snapshot's own name. Required when it was taken outside this console",
    )
    acknowledge_upstream_snapshot: bool = Field(
        False,
        description=(
            "Proceed on a snapshot the upstream product owns. Requires a reason. Deliberately "
            "separate from the billing acknowledgement: they answer different questions"
        ),
    )


class SnapshotRestorePlanResponse(BaseModel):
    """What a restore of this snapshot can do on the instance's storage, read before it runs."""

    storage_driver: Optional[str] = Field(None, description="Driver of the pool behind the root disk, when known")
    restorable: bool = Field(..., description="False when the storage cannot roll back to this snapshot")
    safety_snapshot_supported: bool = Field(
        ..., description="False when no safety snapshot can be kept through the restore (ZFS)"
    )
    newer_snapshots: List[str] = Field(default_factory=list, description="Later snapshots that block it")
    reason: Optional[str] = Field(None, description="Why the restore is limited, in words an operator can act on")


class SnapshotOperationStatusResponse(BaseModel):
    """A snapshot operation's status, for the caller who started it."""

    status: Optional[str] = None
    status_code: Optional[int] = None
    err: Optional[str] = None
