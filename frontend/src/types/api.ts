import type { KernelAdvisoryWarning } from "./kernel-advisory";

/** Request and response types of the Orcastra dashboard API. */

export type VMStatus = "Running" | "Stopped" | "Frozen" | "Error" | "Unknown";

// Every field is named after the LXD key it carries. A live CPU percentage lives on
// InstanceMetrics, which samples over time.
export interface ResourceUsage {
  /** Cumulative CPU time consumed since the instance started, in nanoseconds. Not a percentage. */
  cpu_time_ns: number | null;
  memory_usage: number | null;
  /** Memory the instance can reach, in bytes. The denominator for a usage bar. */
  memory_total: number | null;
  disk_usage: Record<string, number> | null;
  network_counters: Record<
    string,
    {
      bytes_received: number;
      bytes_sent: number;
      packets_received: number;
      packets_sent: number;
    }
  > | null;
}

// Instance Metrics
export type InstanceCpuSampleStatus =
  | "ready"
  | "calculating"
  | "unavailable"
  | "not_applicable";

export type InstanceMetricSection = "cpu" | "memory" | "disk" | "network" | "processes";

/** A virtual machine's lxd-agent: without it LXD reports no CPU, memory or processes. */
export type InstanceGuestAgentStatus = "not_applicable" | "connected" | "unreachable" | "disabled";

export type InstanceRateStatus = "ready" | "calculating" | "unavailable";

// Every field added after the readiness contract is optional, so a newer frontend still
// renders against an older backend while a deploy rolls through.
export interface InstanceMetrics {
  instance_name: string;
  host: string;
  status: VMStatus;
  /** Busy share of the effective vCPUs, 0 to 100. Usable only when cpu_sample_status is ready. */
  cpu_usage_percent: number;
  cpu_busy_vcpus?: number | null;
  cpu_effective_vcpus?: number | null;
  /** Window behind the CPU and network rates, in seconds. */
  sample_window_seconds?: number | null;
  memory_used_bytes: number;
  memory_total_bytes: number;
  memory_usage_percent: number;
  memory_available_bytes?: number | null;
  memory_cache_bytes?: number | null;
  /** True when memory_used_bytes still counts page cache the guest can reclaim. */
  memory_includes_cache?: boolean;
  disk_usage_bytes: Record<string, number>;
  disk_total_bytes?: Record<string, number>;
  disk_read_bytes_per_second?: number | null;
  disk_write_bytes_per_second?: number | null;
  disk_io_window_seconds?: number | null;
  disk_io_status?: InstanceRateStatus;
  /** Why disk I/O is unavailable; absent from older backends and while the rates are measured. */
  disk_io_reason?: "guest_agent" | "storage_driver" | "not_reported" | null;
  disk_io_storage_driver?: string | null;
  network_rx_bytes: Record<string, number>;
  network_tx_bytes: Record<string, number>;
  network_rx_bytes_per_second?: Record<string, number>;
  network_tx_bytes_per_second?: Record<string, number>;
  guest_agent?: InstanceGuestAgentStatus;
  processes: number;
  uptime_seconds: number;
  base_image: string | null;
  ipv4_addresses: string[];
  ipv6_addresses: string[];
  pid: number | null;
  /** Server truth for whether cpu_usage_percent is usable, still sampling, or absent. */
  cpu_sample_status: InstanceCpuSampleStatus;
  /** Sections omitted or incomplete in this sample. Empty or zero can still be valid data. */
  unavailable_sections: InstanceMetricSection[];
  timestamp: string;
  /** Whether the instance's own config caps it. False: the vCPU and memory figures are the
   *  host's size. Absent or null: unknown. */
  cpu_limit_set?: boolean | null;
  memory_limit_set?: boolean | null;
}

export interface VMInfo {
  name: string;
  status: VMStatus;
  status_code: number;
  ip_addresses: string[];
  host: string;
  /** LXD endpoint of the instance's cluster; null for a Tenant. */
  host_endpoint: string | null;
  /** Cluster member the instance runs on; null on a standalone host and for a Tenant. */
  location?: string | null;
  project: string | null;
  architecture: string | null;
  created_at: string | null;
  last_used_at: string | null;
  description: string | null;
  type: string;
  resources: ResourceUsage | null;
  config: Record<string, string> | null;
  // Devices set on the instance itself. A root disk sized at create time lands here.
  // Optional, like expanded_devices: an older backend returns neither.
  devices?: Record<string, Record<string, string>> | null;
  // Devices after profile expansion: what LXD applies. Read the effective root disk from
  // here, since an instance that overrides nothing still has one.
  expanded_devices?: Record<string, Record<string, string>> | null;
  profiles: string[];
  tags: string[];
  /** Specifications after profile expansion. Absent on a summary row and from an older backend. */
  effective?: InstanceEffective | null;
}

export interface VMListResponse {
  total: number;
  vms: VMInfo[];
  nodes: string[];
  lxd_count: number;
  microcloud_count: number;
  incus_count: number;
  // Pagination metadata
  offset: number;
  limit: number;
  has_more: boolean;
  /** Clusters that could not answer this inventory read. */
  unreachable_nodes?: string[];
  /**
   * Why a cluster in unreachable_nodes is missing, when the server knows: "unreachable: did not
   * answer within 30 s" for a list that ran past the inventory wall. Absent for Tenant callers.
   */
  node_errors?: Record<string, string>;
  /** When the list was read off the clusters; a cached answer keeps its read time. */
  collected_at?: string | null;
}

/** How LXD resolved a CPU or memory limit for an instance. */
export type InstanceSpecificationSource =
  | "explicit"
  | "inherited"
  | "default"
  | "unlimited"
  | "unknown";

/** A raw LXD limit plus enough provenance to avoid inventing an effective value. */
export interface InstanceResourceSpecification {
  value: string | null;
  source: InstanceSpecificationSource;
}

export type InstanceRootDiskSource =
  | "explicit"
  | "inherited"
  | "pool_default"
  | "unknown";

export interface InstanceRootDiskSpecification {
  value: string | null;
  pool: string | null;
  source: InstanceRootDiskSource;
}

/** One NIC after profile expansion, with the addresses the guest reports on it. */
export interface InstanceInterface {
  name: string;
  network: string | null;
  /** Host interface or bridge; null for a Tenant. */
  parent: string | null;
  mac: string | null;
  /** Null when the guest's addresses were not read; an empty list when it has none. */
  ipv4: string[] | null;
  ipv6: string[] | null;
  fixed_ipv4: string | null;
  fixed_ipv6: string | null;
}

/** What an instance runs with once its profiles are applied. Null means not reported. */
export interface InstanceEffective {
  cpu: InstanceResourceSpecification;
  memory: InstanceResourceSpecification;
  root_disk: InstanceRootDiskSpecification;
  gpu_count: number | null;
  gpu_devices: string[];
  autostart: "on" | "off" | "unset" | null;
  /** Virtual machines only. */
  secure_boot: boolean | null;
  /** Containers only, and null for a Tenant, like `privileged`. */
  nesting: boolean | null;
  privileged: boolean | null;
  interfaces: InstanceInterface[] | null;
}

/** Tenant-safe projection of the configuration LXD currently applies to one instance. */
export interface InstanceSpecification {
  name: string;
  host: string;
  project: string;
  status: VMStatus;
  type: string;
  architecture: string | null;
  cpu: InstanceResourceSpecification;
  memory: InstanceResourceSpecification;
  root_disk: InstanceRootDiskSpecification;
  gpu_count: number;
  gpu_devices: string[];
}

export interface InstanceSpecificationsResponse {
  total: number;
  instances: InstanceSpecification[];
  /** Scoped cluster ids that could not be read. The list can therefore be incomplete. */
  unreachable_nodes: string[];
  /** Why each of them is missing. Empty for Tenant callers. */
  node_errors?: Record<string, string>;
  collected_at: string;
}

export interface VMCreateRequest {
  name: string;
  description?: string;
  host: string;
  image: string;
  image_server?: string;
  image_protocol?: string;
  project?: string;
  instance_type?: "virtual-machine" | "container";
  profiles?: string[];
  config?: Record<string, string>;
  cloud_init?: string;
  devices?: Record<string, Record<string, string>>;
  start_on_create?: boolean;
}

// Body for the dashboard's POST /instances. Mirrors the backend's
// InstanceCreateRequest: VMCreateRequest plus a blank-VM source, so `image` is
// omitted when source_type is "none" (an empty root disk, no OS).
// VMCreateRequest is the body of OrcaHub's POST /vms, where image is required.
export interface InstanceCreateRequest extends Omit<VMCreateRequest, "image"> {
  image?: string;
  source_type?: "image" | "none";
  /** Version of the server-side preflight plan this request was reviewed against. */
  plan_revision?: string | null;
  /** Explicit warnings the operator accepted. Currently only `networkless`. */
  acknowledgements?: string[];
}

export interface InstanceCreateIssue {
  code: string;
  field?: string | null;
  message: string;
}

export interface InstanceCreateWarning extends InstanceCreateIssue {
  acknowledgement_required: boolean;
}

export interface InstanceCreatePreflightResponse {
  ready: boolean;
  plan_revision: string;
  blockers: InstanceCreateIssue[];
  warnings: InstanceCreateWarning[];
  required_acknowledgements: string[];
  effective: {
    profiles: string[];
    nic_names: string[];
    root_device: string | null;
  };
}

/** Actor-scoped write surface resolved by the server for one cluster. */
export interface InstanceWritePolicy {
  host: string;
  mode: "full" | "safe" | "view_only";
  can_edit_specifications: boolean;
  can_use_advanced_create: boolean;
}

export interface GpuCardListResponse {
  host: string;
  /** Every detected card, display controllers included. */
  gpus: GPUCardInfo[];
  /** Cards detected. */
  total: number;
  /** Cards that count as compute capacity. */
  compute_total?: number;
}

// A browsable image from a remote (simplestreams) catalog. One row per
// distribution/release/variant/architecture/type.
export interface RemoteImageInfo {
  distribution: string;
  release: string;
  variant: string;
  architecture: string;
  type: string; // "container" | "virtual-machine"
  alias: string;
  source: string; // ex; "Custom", "Ubuntu"
  server: string;
  fingerprint: string;
}

export interface RemoteImageListResponse {
  images: RemoteImageInfo[];
  total: number;
}

export interface VMCreateResponse {
  success: boolean;
  message: string;
  vm: VMInfo | null;
  operation_id: string | null;
  /** Durable job identity. Optional while talking to an older backend. */
  job_id?: string | null;
  /** `unknown` still has a durable job and must be reconciled instead of resubmitted. */
  status?: "accepted" | "unknown";
}

export type InstanceOperationPhase =
  | "pending"
  | "preflighting"
  | "submitting"
  | "stopping"
  | "applying"
  | "starting"
  | "verifying";

export type InstanceOperationStatus =
  | "pending"
  | "running"
  | "success"
  | "failure"
  | "partial"
  | "unknown";

export interface InstanceOperationJob {
  job_id: string;
  kind: "create" | "specification";
  instance_name: string;
  host: string;
  project: string;
  phase: InstanceOperationPhase | string;
  status: InstanceOperationStatus;
  operation_id: string | null;
  /** All daemon operations involved, such as create then start. */
  operation_ids?: string[];
  error: string | null;
  outcome?: "success" | "failure" | "partial" | null;
  result: Record<string, unknown> | null;
  verified_readback?: Record<string, unknown> | null;
  created_at: string | null;
  updated_at: string | null;
}

export type EditableSpecificationSource = "instance" | "profile" | "default";

export interface EditableResourceSpecification {
  value: number | null;
  source: EditableSpecificationSource;
}

export interface EditableMemorySpecification {
  value_bytes: number | null;
  source: EditableSpecificationSource;
}

export interface EditableRootDiskSpecification extends EditableMemorySpecification {
  pool: string | null;
  editable: boolean;
  pending_quota_change: boolean;
  reason: string | null;
}

export interface InstanceSpecificationDetail {
  instance_name: string;
  host: string;
  project: string;
  type: string;
  status: VMStatus;
  cpu: EditableResourceSpecification;
  memory: EditableMemorySpecification;
  root_disk: EditableRootDiskSpecification;
  capabilities: {
    live_update: boolean;
    restart_supported: boolean;
  };
  etag: string | null;
}

export interface InstanceSpecificationChange {
  field: "cpu_count" | "memory_bytes" | "root_disk_bytes" | string;
  before: number | null;
  after: number | null;
  source: EditableSpecificationSource | string;
}

export interface InstanceSpecificationNotice {
  code: string;
  message: string;
  field?: string | null;
}

export interface InstanceSpecificationWarning extends InstanceSpecificationNotice {
  requires_acknowledgement: boolean;
}

export interface InstanceSpecificationPreflightRequest {
  host: string;
  project?: string;
  cpu_count?: number;
  memory_bytes?: number;
  root_disk_bytes?: number;
}

export interface InstanceSpecificationPreflightResponse {
  instance_name: string;
  host: string;
  project: string;
  status: VMStatus;
  type: string;
  etag: string | null;
  plan_revision: string;
  execution: "live" | "restart_required" | "stopped";
  changes: InstanceSpecificationChange[];
  warnings: InstanceSpecificationWarning[];
  blockers: InstanceSpecificationNotice[];
  required_acknowledgements: string[];
}

export interface InstanceSpecificationUpdateRequest
  extends InstanceSpecificationPreflightRequest {
  plan_revision: string;
  apply_mode: "live_only" | "graceful_restart";
  acknowledgements?: string[];
}

export interface VMActionRequest {
  host: string;
  project?: string;
  force?: boolean;
  timeout?: number;
}

export interface VMActionResponse {
  success: boolean;
  message: string;
  vm_name: string;
  action: string;
  new_status: VMStatus | null;
}

export interface ImageInfo {
  fingerprint: string;
  aliases: string[];
  description: string;
  architecture: string;
  size: number;
  upload_date: string | null;
  public: boolean;
  type: string;
  /** True when the image was pulled from a remote rather than uploaded here. */
  cached: boolean;
  /** True when the image refreshes itself from its source. */
  auto_update: boolean;
  created_at: string | null;
  last_used_at: string | null;
  expires_at: string | null;
  profiles: string[];
  /**
   * The image store that holds this record. A project with `features.images` keeps its own
   * store and is named here; a project that shares the host's store reads `default`.
   */
  project: string;
  /** Set on the flattened per-host rows the images page builds; the API does not send it. */
  node?: string;
}

export interface ImageListResponse {
  host: string;
  images: ImageInfo[];
  total: number;
  /** The store the rows were read from when one was asked for; null for a fleet-wide read. */
  project?: string | null;
  /** False when a project-by-project walk could not read every store, so the list may be short. */
  complete?: boolean;
  /** False when this host could not be reached, so an empty list is not "it has none". */
  reachable?: boolean;
  /** Why the host could not be reached, when it could not. */
  error?: string | null;
}

/** What is standing between an image and its deletion, straight from the cluster. */
export interface ImageUsageResponse {
  host: string;
  fingerprint: string;
  /** The store that was asked about, as the request named it. */
  project?: string;
  /** Instances on that cluster created from this image, as far as the caller may see. */
  dependents: string[];
  /** Instances created from it in projects the caller may not see. */
  hidden_dependents?: number;
}

// GPU DRM (Direct Rendering Manager) Info
export interface GPUDRMInfo {
  id?: number;
  card_name?: string;
  card_device?: string;
  control_name?: string;
  control_device?: string;
  render_name?: string;
  render_device?: string;
}

// NVIDIA-specific GPU Information
export interface GPUNvidiaInfo {
  // `uuid` is omitted: it is a per-device serial, and NodeResources rides the ungated /nodes
  // body that Technologies reads. The backend keeps it as the card matcher's key.
  cuda_version?: string;
  nvrm_version?: string;
  brand?: string;
  model?: string;
  architecture?: string;
  card_name?: string;
  card_device?: string;
}

// SR-IOV GPU Information
export interface GPUSRIOVInfo {
  current_vfs: number;
  maximum_vfs: number;
  vfs_count: number;
}

// Mediated Device (mdev) Profile for vGPU
export interface GPUMdevProfile {
  name: string;
  api?: string;
  available: number;
  description?: string;
  devices: string[];
}

// Detailed GPU Card Information
export interface GPUCardInfo {
  // Core identification
  /** Position in the reported list. NOT a device selector. */
  index: number;
  /** DRM card id: the value LXD accepts as a gpu device `id`. */
  id?: number | null;
  driver?: string;
  driver_version?: string;
  pci_address?: string;
  usb_address?: string;
  
  // Vendor/Product info
  vendor?: string;
  vendor_id?: string;
  product?: string;
  product_id?: string;
  
  // System topology
  numa_node?: number;
  
  // Usage status
  in_use: boolean;
  used_by?: string;
  
  // Classification and enrichment (compute or display, model, unified memory), set by the backend.
  gpu_class?: "compute" | "integrated" | "display" | "unknown";
  is_compute?: boolean;
  /** Shares system RAM. Orthogonal to gpu_class: a Jetson iGPU is compute and integrated. */
  is_integrated?: boolean;
  /** An operator may pass this card into an instance. */
  attachable?: boolean;
  model_name?: string;
  memory_total?: number;
  memory_shared?: boolean;

  // Detailed info
  drm?: GPUDRMInfo;
  nvidia?: GPUNvidiaInfo;
  sriov?: GPUSRIOVInfo;
  mdev_profiles: GPUMdevProfile[];
}

// ==================== Detected Hardware ====================
// Mirrors backend/app/models/schemas.py. Asset identifiers (system UUID and serial, chassis
// and motherboard serials, disk serial and WWN, NIC MAC) are dropped in the backend and have
// no field on either side.

export interface FirmwareInfo {
  vendor?: string | null;
  version?: string | null;
  date?: string | null;
}

export interface ChassisInfo {
  vendor?: string | null;
  type?: string | null;
  version?: string | null;
}

export interface MotherboardInfo {
  vendor?: string | null;
  product?: string | null;
  version?: string | null;
}

export interface SystemInfo {
  vendor?: string | null;
  product?: string | null;
  family?: string | null;
  version?: string | null;
  type?: string | null;
  firmware?: FirmwareInfo | null;
  chassis?: ChassisInfo | null;
  motherboard?: MotherboardInfo | null;
}

export interface CPUSocketInfo {
  socket?: number | null;
  name?: string | null;
  vendor?: string | null;
  cores: number;
  threads: number;
  /** MHz. */
  frequency?: number | null;
  frequency_turbo?: number | null;
  member?: string | null;
}

export interface CPUTopology {
  /** Empty when the node reported none. Never defaulted to x86_64. */
  architectures: string[];
  /** Logical CPUs. NOT a core count. */
  total: number;
  /** 0 when the node sent no socket topology, which a Jetson does. */
  cores: number;
  threads: number;
  numa_nodes: number;
  sockets: CPUSocketInfo[];
}

export interface MemoryTopology {
  total: number;
  used: number;
  free: number;
  hugepages_total: number;
  hugepages_used: number;
  hugepages_size: number;
}

export interface NetworkPortInfo {
  id?: string | null;
  port?: number | null;
  protocol?: string | null;
  port_type?: string | null;
  transceiver_type?: string | null;
  auto_negotiation?: boolean | null;
  link_detected?: boolean | null;
  /** Mbit/s. */
  link_speed?: number | null;
  link_duplex?: string | null;
}

export interface NetworkCardInfo {
  vendor?: string | null;
  vendor_id?: string | null;
  product?: string | null;
  product_id?: string | null;
  driver?: string | null;
  driver_version?: string | null;
  firmware_version?: string | null;
  pci_address?: string | null;
  numa_node?: number | null;
  ports: NetworkPortInfo[];
  member?: string | null;
}

export interface StorageDeviceInfo {
  id?: string | null;
  device?: string | null;
  model?: string | null;
  type?: string | null;
  size: number;
  numa_node?: number | null;
  removable?: boolean | null;
  read_only?: boolean | null;
  firmware_version?: string | null;
  block_size?: number | null;
  /** 0 means solid state. */
  rpm?: number | null;
  partitions: number;
  member?: string | null;
}

export interface HardwareProfile {
  /** "cluster" when folded over MicroCloud members, so singular facts read differently. */
  scope: string;
  member_count: number;
  /** False when the node returned nothing usable. Show nothing rather than zeros. */
  detected: boolean;
  system?: SystemInfo | null;
  cpu: CPUTopology;
  memory: MemoryTopology;
  networks: NetworkCardInfo[];
  storage_devices: StorageDeviceInfo[];
  storage_types: string[];
}

export interface NodeResources {
  /** Hardware threads. */
  cpu_total: number;
  /** vCPUs allocated to running instances; may exceed cpu_total. */
  cpu_used: number;
  /** Threads not yet allocated, 0 once over-committed. */
  cpu_available: number;
  cpu_allocated?: number;
  cpu_allocation_ratio?: number;
  cpu_overcommitted?: boolean;
  cpu_sockets: number;
  memory_total: number;
  memory_used: number;
  memory_available: number;
  gpu_total: number;
  gpu_used: number;
  gpu_available: number;
  gpu_cards: GPUCardInfo[];
  gpu_cards_total?: number;
  gpu_integrated_total?: number;
  gpu_display_total?: number;
  gpu_unknown_total?: number;
  gpu_vendors?: string[];
  gpu_models?: string[];
  /** LXD reports allocation only. There is no GPU telemetry. */
  gpu_utilization_supported?: boolean;
  /** Usable capacity. On a clustered host a shared backing store is counted once, not once
   * per member, so this can be well below the sum of the pool readings. */
  storage_total: number;
  storage_used: number;
  storage_available: number;
  /** Every member's every pool added up. Equal to storage_total on a standalone host, higher
   * on a cluster with shared storage. */
  storage_raw_total?: number;
  storage_raw_used?: number;
  storage_pools: Array<{
    name: string;
    driver: string;
    /** 'shared' means one backing store behind several members, counted once. 'local' means
     * per-member pools summed. Absent on a standalone host, where the question does not arise. */
    scope?: "shared" | "local";
    /** Which members this row was read from. Absent on a standalone host. */
    members?: string[];
    space_total: number;
    space_used: number;
    space_available: number;
  }>;
  /** At least one part of the read did not come back, so the numbers are floors. */
  degraded?: boolean;
  /** Which parts were lost: 'storage', 'storage:<pool>'. */
  degraded_parts?: string[];
  /** Detected hardware. Absent when the node did not answer, which is not the same as empty. */
  hardware?: HardwareProfile | null;
  /** When this sample was read off the cluster. Absent means unknown; never render it as
   * "now", since an older cached body carries no stamp. */
  collected_at?: string | null;
}

/** The LXD server environment block, filtered by the backend. */
export interface NodeEnvironment {
  // Architecture
  architectures?: string[];
  kernel?: string;
  kernel_architecture?: string;
  kernel_version?: string;
  // Operating System
  os_name?: string;
  os_version?: string;
  // Server Info
  server?: string;
  server_version?: string;
  server_name?: string;
  server_pid?: number;
  server_clustered?: boolean;
  // Driver Info
  driver?: string;
  driver_version?: string;
  // Storage
  storage?: string;
  storage_version?: string;
  // Other
  firewall?: string;
  project?: string;
  // The backend allowlist (PUBLIC_ENVIRONMENT_KEYS in services/lxd/resources.py) drops
  // addresses, certificate, certificate_fingerprint and server_pid, so server_pid above is
  // never set.
  instance_types?: string[];
  storage_supported_drivers?: Array<{ Name?: string; Version?: string; Remote?: boolean }>;
  /** Values are the STRINGS "true" and "false". Boolean("false") is true, so compare. */
  kernel_features?: Record<string, string>;
  lxc_features?: Record<string, string>;
  server_lts?: boolean;
  server_event_mode?: string;
  backup_metadata_version_range?: number[];
  [key: string]: unknown;
}

/** Another track with a newer release than the Cluster's own (backend schemas.HypervisorNewerTrack). */
export interface HypervisorNewerTrack {
  /** "6.x", "5.21 LTS", "7.0 LTS", "stable" */
  track: string;
  version: string;
  /** Snap channel (LXD) or Zabbly repository (Incus) */
  channel: string;
  lts: boolean;
}

/**
 * How the Cluster's hypervisor version compares with the newest release on its own track,
 * computed by the backend from the Snap Store and GitHub feeds (services/hypervisor_releases/).
 */
export interface HypervisorRelease {
  status: "latest" | "update_available" | "ahead" | "not_checked";
  reason: "feed_unreachable" | "stale_feed" | "unknown_version" | "unknown_track" | null;
  engine: "LXD" | "Incus" | null;
  /** "5.21 LTS", "6.x", "7.0 LTS", "stable" */
  track: string | null;
  lts: boolean | null;
  /** The running feature release's track gets no more updates; `channel` is the LTS to move to. */
  track_retired: boolean;
  latest_version: string | null;
  /** ISO 8601; LXD only. */
  released_at: string | null;
  channel: string | null;
  newer_track: HypervisorNewerTrack | null;
  /** When the feed was last read successfully. */
  checked_at: string | null;
  /** When the feed was last tried. */
  attempted_at: string | null;
  /** The members run different versions (a rolling upgrade); the verdict is for the oldest. */
  mixed_versions?: boolean;
  /** Each member's version, oldest first, only while they differ. */
  members?: { member: string; version: string }[] | null;
  /** The (oldest member's) build predates a published security fix; null when no baseline is wired. */
  security_update?: boolean | null;
  /** The first build of its line with that fix. */
  security_fixed_in?: string | null;
}

export interface NodeStatus {
  name: string;
  endpoint: string;
  connected: boolean;
  node_type: string | null;
  /** Whether the host reports itself as part of a cluster. null means not determined yet. */
  clustered?: boolean | null;
  server_version: string | null;
  api_version: string | null;
  /** null when the release check is turned off or the Cluster is not connected. */
  hypervisor_release?: HypervisorRelease | null;
  auth: string | null;
  environment: NodeEnvironment | null;
  error: string | null;
  resources: NodeResources | null;
  tags: string[];
  display_name?: string | null;
  /** Whether the host answered the probe. connected=false with reachable=true means it
   *  answered and refused the dashboard's certificate; reachable=false means it never answered. */
  reachable?: boolean | null;
  /** Server-derived status, so no client re-derives it from booleans. */
  status?: ClusterStatus;
}

export interface NodesStatusResponse {
  nodes: NodeStatus[];
  all_connected: boolean;
  /** When this fan-out was built. Covers nodes that never answered and so carry no
   * resources of their own. */
  collected_at?: string | null;
}

export interface ProjectInfo {
  name: string;
  description: string | null;
  config: Record<string, string> | null;
  used_by: string[];
  host: string;
  tags: string[];
}

// Project usage against its limits (GET /projects/{host}/{project}/usage)
export interface ProjectUsageResponse {
  host: string;
  project: string;
  limits: {
    cpu: number | null;
    memory_bytes: number | null;
    instances: number | null;
    containers: number | null;
    virtual_machines: number | null;
    disk_bytes: number | null;
  };
  used: {
    cpu: number;
    memory_bytes: number;
    instances: number;
    containers: number;
    virtual_machines: number;
  };
  /** False when the instance read failed: the limits are real, the usage is a floor of zero. */
  complete: boolean;
  collected_at: string;
}

export interface ProjectListResponse {
  host: string;
  projects: ProjectInfo[];
  total: number;
  /** False when this host could not be reached, so an empty list is not "it has none". */
  reachable?: boolean;
  /** Why the host could not be reached, when it could not. */
  error?: string | null;
}

export interface ProjectCreateRequest {
  name: string;
  host: string;
  description?: string;
  config?: Record<string, string>;
  max_cpu?: number;
  max_ram?: string;
  max_storage?: string;
}

export interface ProjectCreateResponse {
  success: boolean;
  message: string;
  project: ProjectInfo | null;
}

export interface ErrorResponse {
  error: string;
  detail: string | null;
  code: string | null;
}

export class APIError extends Error {
  /** Seconds the server asked the client to wait (from Retry-After), set on a 429 or 503. */
  public retryAfter?: number;

  constructor(
    message: string,
    public status: number,
    /** FastAPI may return a string, validation array, or structured refusal object. */
    public detail?: unknown,
    retryAfter?: number
  ) {
    super(message);
    this.name = "APIError";
    if (retryAfter !== undefined) this.retryAfter = retryAfter;
  }
}

// ========== LXD Features Types ==========

// Profile Types
export interface ProfileInfo {
  name: string;
  description: string;
  config: Record<string, string>;
  devices: Record<string, Record<string, string>>;
  used_by: string[];
  node: string;
  /** The LXD project that holds this record. Not the projects that consume it: see used_by. */
  project?: string;
}

/** A single profile as read from the daemon, with the version it was read at. */
export interface ProfileDetail extends ProfileInfo {
  /** Send it back as If-Match on an update; a write over someone else's change is a 412. */
  etag?: string | null;
}

export interface ProfileCreateRequest {
  name: string;
  description?: string;
  config?: Record<string, string>;
  devices?: Record<string, Record<string, string>>;
}

/** A map that is sent replaces LXD's whole map; an omitted one is carried through. */
export interface ProfileUpdateRequest {
  description?: string;
  config?: Record<string, string>;
  devices?: Record<string, Record<string, string>>;
}

export interface ProfileWriteResponse {
  success: boolean;
  message: string;
  profile?: ProfileDetail;
}

/**
 * What a fan-out list could not read, cluster by cluster. Every field is optional because a
 * payload cached by an older build carries none of them.
 */
export interface FanoutReachability {
  /** Clusters whose rows are missing: never reached, refused, or the listing itself failed. */
  unreachable_nodes?: string[];
  /** Clusters that answered but lost some rows; node_errors names what was lost. */
  partial_nodes?: string[];
  /**
   * Clusters still reading past the backend's per-cluster wait. Their rows come with a later
   * answer (the backend finishes the read in the background), so the list asks again soon.
   */
  late_nodes?: string[];
  /**
   * Reason per cluster in these lists, prefixed "unreachable:", "forbidden:", "error:",
   * "partial:" or "late:". Absent for Tenant callers, who see the banner without the diagnosis.
   */
  node_errors?: Record<string, string>;
}

/** How an IPAM row's address came to be held. See the backend's IPAMAllocation.allocation. */
export type IPAMAllocationKind = "static" | "dhcp" | "gateway" | "forward" | "load_balancer" | "unknown";

export interface IPAMAllocation {
  address: string;
  type: string;
  used_by: string;
  hardware_address: string;
  network: string;
  node: string;
  project: string;
  allocation: IPAMAllocationKind;
  /** bridge, ovn, macvlan, physical; empty when the network was not found. */
  network_type: string;
  /** The project that holds the network record; empty when the network was not found. */
  network_project: string;
  subnet_ipv4: string;
  subnet_ipv6: string;
}

export interface IPAMListResponse extends FanoutReachability {
  total: number;
  allocations: IPAMAllocation[];
  nodes: string[];
}

export interface ProfileListResponse extends FanoutReachability {
  total: number;
  profiles: ProfileInfo[];
  nodes: string[];
  /** Nodes that could not be reached; their rows are missing from the list above. */
  unreachable_nodes?: string[];
  /** Nodes that answered but could not be read for every project, so their rows may be incomplete. */
  partial_nodes?: string[];
}

export interface ProfileCreateRequest {
  name: string;
  description?: string;
  config?: Record<string, string>;
  devices?: Record<string, Record<string, string>>;
}

// Network Types
export interface NetworkInfo {
  name: string;
  description: string;
  type: string;
  managed: boolean;
  config: Record<string, string>;
  used_by: string[];
  status: string;
  /** Set per row by the fan-out. */
  node?: string;
  /** The LXD project that holds this record. Not the projects that consume it: see used_by. */
  project?: string;
}

export interface NetworkListResponse {
  total: number;
  networks: NetworkInfo[];
  nodes: string[];
  /** Nodes that could not be reached; their networks are missing from `networks`. */
  unreachable_nodes?: string[];
  /** Nodes that answered but could not be read for every project, so their rows may be incomplete. */
  partial_nodes?: string[];
}

export interface NetworkCreateRequest {
  name: string;
  description?: string;
  type: string;
  config?: Record<string, string>;
}

// Network ACL Types
export interface NetworkACLInfo {
  name: string;
  description: string;
  ingress: Array<Record<string, any>>;
  egress: Array<Record<string, any>>;
  config: Record<string, string>;
  used_by: string[];
  node?: string;
  /** The LXD project that holds this record. Not the projects that consume it: see used_by. */
  project?: string;
}

/** A single ACL as read from the daemon, with the version it was read at. */
export interface NetworkACLDetail extends NetworkACLInfo {
  /** Send it back as If-Match on an update; a write over someone else's change is a 412. */
  etag?: string | null;
}

export interface NetworkACLListResponse extends FanoutReachability {
  total: number;
  acls: NetworkACLInfo[];
  nodes: string[];
  /** Nodes that could not be reached; their rows are missing from the list above. */
  unreachable_nodes?: string[];
  /** Nodes that answered but could not be read for every project, so their rows may be incomplete. */
  partial_nodes?: string[];
}

export interface NetworkACLCreateRequest {
  name: string;
  description?: string;
  ingress?: Array<Record<string, any>>;
  egress?: Array<Record<string, any>>;
  config?: Record<string, string>;
}

// Storage Pool Types
export interface StoragePoolInfo {
  name: string;
  description: string;
  /** Null for a Tenant, with `status`, and `config` empty: a pool is shared storage. */
  driver: string | null;
  config: Record<string, string>;
  used_by: string[];
  status: string | null;
  node?: string;
}

export interface StoragePoolListResponse extends FanoutReachability {
  total: number;
  pools: StoragePoolInfo[];
  nodes: string[];
}

export interface StoragePoolCreateRequest {
  name: string;
  description?: string;
  driver: string;
  config?: Record<string, string>;
}

// Storage Volume Types
export interface StorageVolumeInfo {
  name: string;
  type: string;
  pool: string;
  description: string;
  config: Record<string, string>;
  used_by: string[];
  content_type: string;
  node?: string;
  /** The LXD project that holds the volume. */
  project?: string;
  /** Cluster member that holds it; empty for a shared pool or a single host, null for a Tenant. */
  location?: string | null;
}

export interface StorageVolumeListResponse extends FanoutReachability {
  total: number;
  volumes: StorageVolumeInfo[];
  nodes: string[];
}

export interface StorageVolumeCreateRequest {
  name: string;
  pool: string;
  type?: string;
  description?: string;
  config?: Record<string, string>;
  content_type?: string;
}

// Warning Types
export interface WarningInfo {
  uuid: string;
  location: string;
  /** The registered node that reported it, distinct from `location`, the cluster member. */
  source_node: string;
  project: string;
  type: string;
  count: number;
  first_seen_at: string;
  last_seen_at: string;
  last_message: string;
  severity: string;
  status: string;
}

export interface WarningListResponse extends FanoutReachability {
  total: number;
  warnings: WarningInfo[];
  nodes: string[];
}

// Server Types
export interface ServerInfo {
  node: string;
  node_type: string;  // LXD, Incus, or MicroCloud
  api_version: string;
  auth: string;
  config: Record<string, any>;
  environment: Record<string, string>;
  public: boolean;
}

export interface ServerListResponse extends FanoutReachability {
  servers: ServerInfo[];
  total: number;
}

// Identity Types
export interface IdentityInfo {
  id: string;
  name: string;
  type: string;
  auth_type: string;
  groups: string[];
  node: string;
  /** lxd: an identity; incus: a trust-store certificate (id is its fingerprint, no groups). */
  engine?: "lxd" | "incus";
  /** Incus only: whether the certificate is held to `projects`. */
  restricted?: boolean | null;
  projects?: string[] | null;
}

export interface IdentityListResponse extends FanoutReachability {
  total: number;
  identities: IdentityInfo[];
  nodes: string[];
  /** Engine per answering cluster. */
  node_engines?: Record<string, "lxd" | "incus">;
}

// Group Types
export interface GroupIdentities {
  tls: string[];
  oidc: string[];
}

export interface GroupInfo {
  name: string;
  description: string;
  identities: GroupIdentities;
  permissions: Array<Record<string, any>>;
  node: string;
}

export interface GroupListResponse extends FanoutReachability {
  total: number;
  groups: GroupInfo[];
  nodes: string[];
  /** Clusters not asked because their engine (Incus) has no groups. */
  unsupported_nodes?: string[];
}

export interface GroupCreateRequest {
  name: string;
  description?: string;
  permissions?: Array<{
    entity_type: string;
    url: string;
    entitlement: string;
  }>;
}

export interface GroupUpdateRequest {
  description?: string;
  permissions?: Array<{
    entity_type: string;
    url: string;
    entitlement: string;
  }>;
}

export interface IdentityAddRequest {
  auth_type: "tls" | "oidc";
  identity_id: string;
}

// ========== Cluster Registration Types ==========

export enum ClusterStatus {
  PENDING = "pending",
  NOT_AUTHORIZED = "not_authorized",
  ONLINE = "online",
  OFFLINE = "offline",
  ERROR = "error"
}

export interface ClusterRegisterRequest {
  cluster_id: string;
  display_name: string;
  endpoint: string;
  /** How long the client certificate lasts; absent is the deployment default. */
  certificate_lifetime?: CertificateLifetime;
  /** Register a server that looks like one already registered. Only an Administrator may. */
  same_server_confirmed?: boolean;
  /** One of the registration organizations. Absent, with no own_name, is the server's default. */
  organization_id?: number;
  /** Register it under the caller's own name, in no organization. */
  own_name?: boolean;
  zone?: string;
  merchant_id?: string;
  location?: {
    region_id: string;
    country_code: string;
    country_name: string;
    region_name: string;
    city: string;
    latitude: number;
    longitude: number;
    timezone: string;
    continent: string;
  };
}

// ========== Cluster Members Types ==========

export interface ClusterMember {
  server_name: string;
  url: string;
  database: boolean;
  status: string;
  message: string;
  roles: string[];
  architecture: string | null;
  failure_domain: string | null;
  description: string | null;
  groups: string[];
}

export interface ClusterMembersResponse {
  node: string;
  is_clustered: boolean;
  cluster_enabled: boolean;
  members: ClusterMember[];
  total: number;
}

export interface MemberResources {
  member_name: string;
  /** Hardware threads. */
  cpu_total: number;
  /** vCPUs allocated to the running instances placed here; may exceed cpu_total. */
  cpu_used: number;
  /** Threads not yet allocated, 0 once over-committed. */
  cpu_available: number;
  /** Allocation as a percentage of threads; above 100 the member is over-committed. */
  cpu_usage_percent: number;
  cpu_allocated?: number;
  cpu_allocation_ratio?: number;
  cpu_overcommitted?: boolean;
  memory_total: number;
  memory_used: number;
  memory_available: number;
  memory_usage_percent: number;
  gpu_total: number;
  gpu_used: number;
  gpu_available: number;
  gpu_cards: GPUCardInfo[];
  gpu_cards_total?: number;
  gpu_integrated_total?: number;
  gpu_display_total?: number;
  gpu_unknown_total?: number;
  gpu_vendors?: string[];
  gpu_models?: string[];
  gpu_utilization_supported?: boolean;
  /** Sum of every pool row below: what this member can place work on, shared pools included. */
  storage_total: number;
  storage_used: number;
  storage_available: number;
  storage_usage_percent: number;
  /** Pools on this member's own disks. */
  storage_local_total?: number;
  storage_local_used?: number;
  /** Cluster-wide pools (ceph and the like) reachable from this member; counted once at cluster level. */
  storage_shared_total?: number;
  storage_shared_used?: number;
  /** A pool's space could not be read for this member, so the storage figures are a floor. */
  storage_partial?: boolean;
  storage_pools: Array<{
    name: string;
    driver: string;
    space_total: number;
    space_used: number;
    space_available: number;
    /** "local" is this member's own disk, "shared" is the cluster's store seen from here. */
    scope?: "local" | "shared";
    members?: string[];
  }>;
  instances_count: number;
  instances_running: number;
  /** The instance list could not be read in full: the counts and the CPU allocation are a floor. */
  instances_partial?: boolean;
  /** When this sample was read off the cluster. Absent means unknown, never "now". */
  collected_at?: string | null;
  /** At least one part of the read did not come back, so the numbers above are floors. */
  degraded?: boolean;
  /** Which parts were lost: "storage", "storage:<pool>", "instances". */
  degraded_parts?: string[];
}

export interface ClusterInfo {
  cluster_id: string;
  display_name: string;
  /** LXD API endpoint; null for a Tenant. */
  endpoint: string | null;
  zone?: string;
  /** Hypervisor family. null until the certificate is trusted and a real read is possible. */
  cluster_type: string | null;
  /** Whether the host reports itself as part of a cluster. null means not determined yet. */
  clustered?: boolean | null;
  merchant_id?: string;
  status: ClusterStatus;
  has_certificate: boolean;
  certificate_common_name?: string;
  labels: Record<string, string>;
  created_at?: string;
  last_checked?: string;
  error_message?: string;
  location?: GeoLocation;
}

export interface ClusterRegisterResponse {
  success: boolean;
  message: string;
  cluster_id: string;
  status: ClusterStatus;
  certificate_generated: boolean;
  trust_added: boolean;
  certificate?: string;
  cluster_type?: string;  // Auto-detected: "LXD", "MicroCloud", or "Incus"
  /** Regenerate: the new certificate is pending until POST /certificates/verify activates it. */
  pending_cert_id?: string | null;
  cli_command?: string | null;
  identity_name?: string | null;
  fingerprint?: string | null;
  previous_fingerprint?: string | null;
  certificate_lifetime?: CertificateLifetime | null;
  /** When the issued certificate expires, read from the certificate itself. */
  certificate_expires_at?: string | null;
  /** Vault issued a shorter certificate than the lifetime chosen. */
  lifetime_shortened?: boolean;
  /** Registration: the organization the cluster belongs to. */
  organization_id?: number | null;
  organization_name?: string | null;
  /** Registration: the cluster is under the caller's own name. */
  own_name?: boolean;
}

/** An organization a cluster can be registered into, or the caller's own name when there is no id. */
export interface RegistrationPlace {
  organization_id: number | null;
  name: string | null;
  /** The caller runs it, so they keep deciding about the cluster. */
  runs: boolean;
  /** Who added the caller, when they did not create it. */
  added_by: string | null;
}

export interface RegistrationOrganizations {
  /** Null when the caller has to say. */
  default: RegistrationPlace | null;
  options: RegistrationPlace[];
}

export interface ClusterAuthCheckRequest {
  cluster_id: string;
}

export interface ClusterAuthCheckResponse {
  cluster_id: string;
  connected: boolean;
  authenticated: boolean;
  status: ClusterStatus;
  message: string;
  server_info?: Record<string, any>;
  cluster_type?: string;  // Auto-detected after authentication: "LXD", "MicroCloud", or "Incus"
  clustered?: boolean | null;  // Read from the authenticated payload; null when not determined
}

export interface ClusterListResponse {
  clusters: ClusterInfo[];
  total: number;
  /** Clusters whose status check is still running; a later answer carries their status. */
  late_nodes?: string[];
  /** When the list was read; a cached answer keeps its read time. */
  collected_at?: string | null;
}

/** Machine-readable reason behind a status. Copy keys off this, never off `reason`. */
export enum AvailabilityReason {
  OK = "ok",
  UNTRUSTED_CERTIFICATE = "untrusted_certificate",
  UNREACHABLE = "unreachable",
  NO_CERTIFICATE = "no_certificate",
  UNKNOWN = "unknown",
}

/** One row for a cluster picker. Carries no hardware detail. */
export interface ClusterAvailability {
  /** Cluster id. The exact value a create request sends as its node. */
  name: string;
  display_name: string;
  /** Absent for a tenant: the backend strips it (nodes._availability_for_user). */
  endpoint?: string | null;
  status: ClusterStatus;
  reason_code: AvailabilityReason;
  reason?: string | null;
  node_type?: string | null;
  checked_at: string;
  available: boolean;
}

export interface ClusterAvailabilityResponse {
  clusters: ClusterAvailability[];
  online_count: number;
  total_count: number;
  source: "nodes_cache" | "availability_cache" | "probe";
  generated_at: string;
}

export interface ClusterDeleteResponse {
  success: boolean;
  message: string;
  cluster_id: string;
  /** Trust entries the dashboard could not remove from the cluster, as CLI lines. */
  manual_trust_commands?: string[];
  /** False when the dashboard could not prove its own trust entries removed. */
  trust_cleanup_complete?: boolean;
}

export interface VersionInfo {
  app_version: string;
  /** The API contract version; app_version is the build. Always sent. */
  api_version: string;
  build_date?: string | null;
  build_commit?: string | null;
  environment: string;
}

export interface SystemSettings {
  read_only_mode: boolean;
  api_version: string;
  debug: boolean;
  /**
   * Whether this deployment mounted the snapshot schedule routes.
   *
   * important: optional because a console can be newer than its backend during a rolling
   * deploy. `undefined` means "not stated"; disable a control only on an explicit `false`.
   */
  snapshot_schedules_enabled?: boolean;
  instance_files_enabled?: boolean;
  instance_files_max_transfer_bytes?: number;
  /** Whether the guest credentials routes answer (off: 503 feature_disabled). Same three-state rule. */
  guest_credentials_enabled?: boolean;
  /** Whether a Tenant with the Rebuild grant may rebuild (off when an operator set a limit to 0). */
  tenant_rebuild_enabled?: boolean;
  /** Whether this deployment mounted the task journal routes. Same three-state rule. */
  task_journal_enabled?: boolean;
  /** Read-only Migration Center planning and history capability. */
  migration_center_enabled?: boolean;
  /** Independently staged mutation capabilities. Instance copy and move are on by default. */
  migration_durable_copy_enabled?: boolean;
  migration_instance_move_enabled?: boolean;
  migration_project_member_relocation_enabled?: boolean;
  migration_project_cross_cluster_enabled?: boolean;
  /** Rollback and Finalize of a retained move. */
  migration_recovery_actions_enabled?: boolean;
  /** Whether the retained source is deleted automatically when retention ends. */
  migration_auto_cleanup_enabled?: boolean;
  /** Whether a running source is stopped for the transfer and its target started after. */
  migration_running_source_enabled?: boolean;
  migration_default_retention_hours?: number;
}

// My Keys
export interface KeyInfo {
  id: string;
  name: string;
  node: string;
  project: string;
  auth_level: string;
  created_at: string;
  expires_at?: string | null;
  is_expired: boolean;
  identity_id: string;
  group_name: string;
  fingerprint: string;
  /** lxd: an identity in a group; incus: a trust-store certificate (identity_id is its fingerprint). */
  engine?: "lxd" | "incus";
}

/** GET /my-keys/capability: whether a key can be issued on one cluster, and why not. */
export interface KeyCapability {
  node: string;
  engine: "lxd" | "incus" | null;
  allowed: boolean;
  reason?: string | null;
  version?: string | null;
  minimum?: string | null;
  /** Set when keys are allowed but the cluster's line still lacks fixes a newer track carries. */
  notice?: string | null;
}

export interface KeyCreateRequest {
  name: string;
  node: string;
  project: string;
  auth_level: string;
  expire_days: number;
}

export interface KeyListResponse {
  total: number;
  active: number;
  expired: number;
  keys: KeyInfo[];
}

// ========== Monitoring Types ==========

export interface CPUMetrics {
  usage_percent: number;
  total_cores: number;
  used_cores: number;
  load_average: number[];
}

export interface MemoryMetrics {
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  cached_bytes: number;
  usage_percent: number;
}

export interface DiskMetrics {
  pool_name: string;
  driver: string;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  usage_percent: number;
}

export interface NetworkMetrics {
  interface: string;
  rx_bytes: number;
  tx_bytes: number;
  rx_packets: number;
  tx_packets: number;
  rx_errors: number;
  tx_errors: number;
  rx_dropped: number;
  tx_dropped: number;
}

export interface InstanceStats {
  total: number;
  running: number;
  stopped: number;
  frozen: number;
  error: number;
  containers: number;
  virtual_machines: number;
}

export interface NodeMetrics {
  node_name: string;
  display_name?: string | null;
  endpoint: string;
  connected: boolean;
  node_type?: string | null;
  cpu: CPUMetrics;
  memory: MemoryMetrics;
  storage: DiskMetrics[];
  network: NetworkMetrics[];
  instances: InstanceStats;
  uptime_seconds: number;
  server_version?: string | null;
  timestamp: string;
}

export interface ClusterMetrics {
  cluster_id: string;
  total_nodes: number;
  online_nodes: number;
  inactive_nodes: number;
  cpu: CPUMetrics;
  memory: MemoryMetrics;
  storage: DiskMetrics;
  instances: InstanceStats;
  nodes: NodeMetrics[];
  timestamp: string;
}

export interface SystemOverview {
  total_clusters: number;
  online_clusters: number;
  total_nodes: number;
  online_nodes: number;
  total_instances: number;
  running_instances: number;
  stopped_instances: number;
  total_containers: number;
  total_vms: number;
  cpu_allocation_percent: number;
  memory_allocation_percent: number;
  storage_allocation_percent: number;
  total_cpu_cores: number;
  used_cpu_cores: number;
  total_memory_bytes: number;
  used_memory_bytes: number;
  total_storage_bytes: number;
  used_storage_bytes: number;
  clusters: ClusterMetrics[];
  timestamp: string;
}

// ========== Monitoring Dashboard Types ==========

export interface ClusterMonitoringMetrics {
  // The host figures below are null for a Tenant.
  node_name: string;
  node_type: string | null;
  is_online: boolean;
  cluster_status?: string; // a ClusterStatus value
  status_message?: string;
  /** This collection ran out of time on the Cluster; its figures are partial until the next one. */
  collection_timed_out?: boolean;
  cpu_total: number | null;
  cpu_used: number | null;
  cpu_usage_percent: number | null;
  cpu_allocated?: number | null;
  cpu_allocation_ratio?: number | null;
  cpu_overcommitted?: boolean | null;
  memory_total_bytes: number | null;
  memory_used_bytes: number | null;
  memory_usage_percent: number | null;
  storage_total_bytes: number | null;
  storage_used_bytes: number | null;
  storage_usage_percent: number | null;
  gpu_total: number | null;
  gpu_used: number | null;
  gpu_available?: number | null;
  gpu_cards_total?: number | null;
  gpu_integrated_total?: number | null;
  gpu_display_total?: number | null;
  gpu_models?: string[];
  gpu_utilization_supported?: boolean | null;
  instance_count: number;
  running_instances: number;
  container_count?: number;
  vm_count?: number;
  /** Hardware threads busy running this Cluster's instances; null until there is a reading. */
  cpu_busy_threads?: number | null;
  cpu_busy_percent?: number | null;
  cpu_status?: InstanceRateStatus;
  cpu_reporting_instances?: number;
}

export interface InstanceMonitoringSummary {
  name: string;
  host: string;
  project?: string | null;
  type: string;
  status: string;
  /** Busy share of the instance's effective vCPUs; null until cpu_status is ready. */
  cpu_usage: number | null;
  cpu_status?: InstanceRateStatus;
  cpu_busy_vcpus?: number | null;
  cpu_vcpus?: number | null;
  /** Includes reclaimable page cache unless memory_includes_cache is false. */
  memory_usage_bytes: number;
  /** False when memory_usage_bytes leaves out reclaimable page cache; absent from older backends. */
  memory_includes_cache?: boolean;
  memory_limit_bytes: number;
  disk_usage_bytes: number;
  /** Lifetime totals since the instance started. */
  network_rx_bytes: number;
  network_tx_bytes: number;
  network_rx_bytes_per_sec?: number | null;
  network_tx_bytes_per_sec?: number | null;
  /** Whether the instance's own config caps it. False: the vCPU and memory figures are the
   *  host's size. Absent or null: unknown. */
  cpu_limit_set?: boolean | null;
  memory_limit_set?: boolean | null;
}

export interface StoragePoolMetrics {
  name: string;
  /** The registered cluster this pool was read through; the disk may sit on another member. */
  node: string;
  /** Cluster members this row covers. A standalone host lists itself as its one member. */
  members?: string[];
  /** 'shared': one backing store counted once. 'local': per-member pools summed. */
  scope?: "shared" | "local" | null;
  driver: string;
  total_bytes: number;
  used_bytes: number;
  available_bytes: number;
  usage_percent: number;
}

export interface WarningsSummary {
  total: number;
  critical: number;
  warning: number;
  info: number;
}

export interface NodeMetricsPoint {
  /** Busy share of the Cluster's hardware threads; null when no reading existed then. */
  cpu_usage_percent: number | null;
  memory_usage_percent: number;
  storage_usage_percent: number;
  /** Legacy lifetime counters, absent on points that carry rates. */
  network_rx_bytes?: number;
  network_tx_bytes?: number;
  network_rx_bytes_per_sec?: number | null;
  network_tx_bytes_per_sec?: number | null;
  running_instances: number;
}

export interface MetricsHistoryPoint {
  timestamp: string;
  /** Busy share of the reporting hardware threads; null when no reading existed then. */
  cpu_usage_percent: number | null;
  memory_usage_percent: number;
  storage_usage_percent?: number;
  /** Legacy lifetime counters; 0 on points that carry the per-second rates. */
  network_rx_bytes: number;
  network_tx_bytes: number;
  network_rx_bytes_per_sec?: number | null;
  network_tx_bytes_per_sec?: number | null;
  disk_io_bytes: number;
  running_instances: number;
  nodes?: Record<string, NodeMetricsPoint>;
}

export interface MonitoringDashboardResponse {
  // The host figures below are null for a Tenant.
  timestamp: string;
  
  // Cluster Overview
  total_nodes: number;
  online_nodes: number;
  inactive_nodes: number;
  /** Clusters whose capacity went into the totals below. 0: no total is a reading. Absent or
   *  null from an older backend. */
  clusters_reporting?: number | null;
  /** Clusters in the caller's scope, reporting or not. */
  clusters_total?: number | null;
  
  // Instance Overview
  total_instances: number;
  running_instances: number;
  stopped_instances: number;
  other_instances: number;
  container_count: number;
  vm_count: number;
  
  // Aggregated Resources (Allocation)
  total_cpu: number | null;
  used_cpu: number | null;
  cpu_usage_percent: number | null;
  
  /** Deprecated alias of cpu_busy_percent (0 while that is null). */
  realtime_cpu_percent: number | null;
  /** Hardware threads busy running instances, across the Clusters that reported. */
  cpu_busy_threads?: number | null;
  cpu_busy_percent?: number | null;
  cpu_status?: InstanceRateStatus;
  cpu_reporting_instances?: number;
  /** Hardware threads of the Clusters that reported: the cpu_busy_percent denominator. */
  cpu_reporting_threads?: number | null;
  
  total_memory_bytes: number | null;
  used_memory_bytes: number | null;
  /** null when no Cluster reported a memory total, never 0 for 0/0. */
  memory_usage_percent: number | null;
  
  // Real-time memory usage from running instances
  realtime_memory_bytes: number | null;
  realtime_memory_percent: number | null;
  
  total_storage_bytes: number | null;
  used_storage_bytes: number | null;
  storage_usage_percent: number | null;
  
  total_gpu: number | null;
  total_gpu_cards?: number | null;
  /** Display-only controllers among total_gpu_cards; null for a tenant. */
  total_gpu_display_cards?: number | null;
  /** Integrated graphics among total_gpu_cards; null for a tenant. */
  total_gpu_integrated_cards?: number | null;
  used_gpu: number | null;
  
  // Detailed Metrics
  nodes: ClusterMonitoringMetrics[];
  storage_pools: StoragePoolMetrics[];
  /** Per Cluster, the leaders of CPU, memory, disk and network rate. */
  consumers?: InstanceMonitoringSummary[];
  top_cpu_consumers: InstanceMonitoringSummary[];
  top_memory_consumers: InstanceMonitoringSummary[];
  
  // Warnings
  warnings: WarningsSummary | null;
  
  // Meta
  collection_time_ms: number;
}

// ========================
// System Resource Usage Types
// ========================

/** Cgroup limits and usage of the backend container itself. `memory`, `cpu` and `workers`
 *  are the detailed reads; the flat `memory_limit`/`cpu_limit` stay for older clients. */
export interface ContainerMemory {
  limit: number | null;
  current: number | null;
  anon: number | null;
  file: number | null;
  /** current minus reclaimable page cache: the figure docker stats prints. */
  used: number | null;
  percent: number | null;
}

export interface ContainerCPU {
  /** CPUs the cgroup quota allows, null when unlimited. */
  limit: number | null;
  usage_usec: number | null;
  /** Percent of the quota over `window_seconds`, null on the first read of a worker. */
  percent: number | null;
  window_seconds: number | null;
  nr_throttled: number | null;
  throttled_usec: number | null;
}

export interface WorkerInfo {
  pid: number;
  memory_rss: number;
  uptime_seconds: number;
}

export interface WorkersInfo {
  count: number;
  /** WEB_CONCURRENCY as configured, null when unset. */
  expected: number | null;
  answering_pid: number;
  master_pid: number | null;
  master_uptime_seconds: number | null;
  total_rss: number;
  workers: WorkerInfo[];
}

export interface ContainerInfo {
  is_containerized: boolean;
  runtime: string;
  cgroup_version: string | null;
  memory_limit: number | null;
  cpu_limit: number | null;
  container_id: string | null;
  memory: ContainerMemory | null;
  cpu: ContainerCPU | null;
  workers: WorkersInfo | null;
}

/** One host filesystem, with every mountpoint the container reaches it through. */
export interface HostFilesystem {
  device: string;
  fstype: string;
  mountpoints: string[];
  total: number;
  used: number;
  free: number;
  percent: number;
}

/** Cumulative CPU seconds since boot, summed over every CPU of the machine. */
export interface HostCpuTimes {
  busy_seconds: number;
  total_seconds: number;
}

/** The kernel's view of the machine the backend runs on: on an LXD virtual machine, the VM. */
export interface HostInfo {
  cpu: CPUInfo;
  memory: MemoryInfo;
  filesystems: HostFilesystem[];
  boot_time: string;
  uptime_seconds: number;
  is_virtual_machine: boolean | null;
  platform_vendor: string | null;
  /** Machine-wide counters, so two answers from different workers still give a true delta.
   *  Absent from a backend older than this field. */
  cpu_times?: HostCpuTimes | null;
  /** How long a window `cpu.percent` covers: the gap since the answering worker last sampled. */
  cpu_window_seconds?: number | null;
}

export interface CPUInfo {
  percent: number;
  count_logical: number;
  count_physical: number;
  frequency_current: number | null;
  frequency_max: number | null;
  load_avg_1m: number | null;
  load_avg_5m: number | null;
  load_avg_15m: number | null;
}

export interface MemoryInfo {
  total: number;
  available: number;
  used: number;
  percent: number;
  swap_total: number;
  swap_used: number;
  swap_percent: number;
}

export interface DiskInfo {
  device: string;
  mountpoint: string;
  fstype: string;
  total: number;
  used: number;
  free: number;
  percent: number;
}

export interface NetworkInterfaceInfo {
  name: string;
  bytes_sent: number;
  bytes_recv: number;
  packets_sent: number;
  packets_recv: number;
  is_up: boolean;
  speed: number | null;
  addresses: string[];
}

export interface ProcessInfo {
  pid: number;
  cpu_percent: number;
  memory_percent: number;
  memory_rss: number;
  memory_vms: number;
  threads: number;
  open_files: number;
  connections: number;
  create_time: string;
  uptime_seconds: number;
  io_read_bytes: number | null;
  io_write_bytes: number | null;
}

export interface PythonInfo {
  version: string;
  implementation: string;
  compiler: string;
}

export interface OSInfo {
  system: string;
  release: string;
  version: string;
  machine: string;
  hostname: string;
  boot_time: string;
  uptime_seconds: number;
}

// `cpu`, `memory`, `disks`, `process` and `os` mix scopes (cgroup counts and limits beside
// host-wide percent, load and uptime) and stay for older clients; new consumers read `host`
// and `container`.
export interface SystemResourceUsage {
  timestamp: string;
  container: ContainerInfo | null;
  cpu: CPUInfo;
  memory: MemoryInfo;
  disks: DiskInfo[];
  network: NetworkInterfaceInfo[];
  process: ProcessInfo | null;
  python: PythonInfo;
  os: OSInfo;
  /** The kernel's view; null from a backend older than this field. */
  host: HostInfo | null;
  /** Which namespace `network` describes: the container's when containerised. */
  network_scope: "container" | "host";
}

// ========================
// Certificate Management Types
// ========================

export enum CertificateStatus {
  VALID = "valid",
  EXPIRING = "expiring",
  EXPIRED = "expired",
  UNKNOWN = "unknown",
  PENDING_RENEWAL = "pending_renewal"
}

export enum CertificateTTLOption {
  ONE_MONTH = "720h",
  TWO_MONTHS = "1440h",
  THREE_MONTHS = "2160h",
  FOUR_MONTHS = "2880h",
  FIVE_MONTHS = "3600h",
  SIX_MONTHS = "4320h",
  ONE_YEAR = "8760h"
}

/**
 * How long a cluster's client certificate lasts. `default` is the deployment's own length and
 * `longest` runs until the issuing certificate authority expires; the rest are the periods.
 */
export type CertificateLifetime = "default" | `${CertificateTTLOption}` | "longest";

export interface CertificateLifetimeOption {
  value: CertificateLifetime;
  label: string;
  /** When a certificate issued now would expire. */
  expires_at?: string | null;
  available: boolean;
  reason?: string | null;
}

export interface CertificateLifetimeOptions {
  default: CertificateLifetime;
  options: CertificateLifetimeOption[];
}

export interface CertificateInfo {
  cluster_id: string;
  common_name?: string | null;
  endpoint?: string | null;
  issuer?: string | null;
  issued_at?: string | null;
  expires_at?: string | null;
  days_until_expiry?: number | null;
  status: CertificateStatus;
  /** LXD fingerprint: lowercase sha256 of the DER, as `lxc config trust list` prints it. */
  fingerprint?: string | null;
  has_pending_renewal: boolean;
  serial_number?: string | null;
  pending_fingerprint?: string | null;
  /** Trust entries of certificates this dashboard replaced on the cluster. */
  superseded?: SupersededTrust[];
  /** Registered hypervisor type (LXD, MicroCloud, Incus); null until the first trusted read. */
  cluster_type?: string | null;
  /** The lifetime this certificate was issued for; null for one issued before the choice existed. */
  lifetime?: CertificateLifetime | null;
}

export type SupersededTrustState = "pending" | "failed" | "removed" | "cancelled";

export interface SupersededTrust {
  fingerprint: string;
  reason: string;
  state: SupersededTrustState;
  identity_name?: string | null;
  superseded_at: string;
  due_at?: string | null;
  removed_at?: string | null;
  already_gone: boolean;
  attempts: number;
  last_error?: string | null;
  /** CLI line that removes the entry by hand, while it is still on the cluster. */
  manual_command?: string | null;
}

export interface PendingCertificateResponse {
  cluster_id: string;
  pending_cert_id?: string | null;
  fingerprint?: string | null;
  certificate: string;
  cli_command: string;
  identity_name?: string | null;
  created_at?: string | null;
}

export interface TrustCleanupResponse {
  cluster_id: string;
  message: string;
  outcomes: Record<string, string>;
  superseded: SupersededTrust[];
}

export interface CertificateListResponse {
  certificates: CertificateInfo[];
  total: number;
  expiring_count: number;
  expired_count: number;
}

export interface CertificateRenewalRequest {
  cluster_id: string;
  /** Absent keeps the cluster's last choice, else six months. */
  ttl?: CertificateLifetime;
  trust_password?: string;
}

export interface CertificateRenewalResponse {
  success: boolean;
  message: string;
  cluster_id: string;
  auto_renewed: boolean;
  requires_manual_trust: boolean;
  certificate?: string;
  cli_command?: string;
  pending_cert_id?: string;
  fingerprint?: string | null;
  previous_fingerprint?: string | null;
  certificate_lifetime?: CertificateLifetime | null;
  certificate_expires_at?: string | null;
  lifetime_shortened?: boolean;
}

export interface CertificateVerifyRequest {
  cluster_id: string;
  pending_cert_id?: string;
}

export interface CertificateVerifyResponse {
  success: boolean;
  message: string;
  cluster_id: string;
  verified: boolean;
  activated: boolean;
  fingerprint?: string | null;
  previous_fingerprint?: string | null;
}

export interface CertificateWarning {
  cluster_id: string;
  display_name: string;
  warning_type: string;
  severity: string;
  message: string;
  days_until_expiry?: number | null;
  expires_at?: string | null;
  endpoint?: string | null;
}

export interface SystemWarningsResponse {
  total: number;
  critical: number;
  warning: number;
  info: number;
  lxd_warnings: WarningInfo[];
  certificate_warnings: CertificateWarning[];
  node_warnings: CertificateWarning[];
  /** Optional: absent from responses older than the host kernel advisories. */
  kernel_advisories?: KernelAdvisoryWarning[];
  /** Clusters whose kernels were not read, so their absence from kernel_advisories proves nothing. */
  kernel_advisories_unread?: string[];
  /** Why each member kernel could not be read. Empty for Tenant callers. */
  kernel_advisories_errors?: Record<string, string>;
  /** True when the kernel assessment failed outright; the empty list is then not an all-clear. */
  kernel_advisories_failed?: boolean;
  nodes: string[];
  unreachable_nodes?: string[];
  partial_nodes?: string[];
  node_errors?: Record<string, string>;
}

// ============================================
// External Integrations (OrcaHub)
// ============================================

export interface ClusterPermission {
  cluster_id: string;
  // Present on the /validate response, which resolves the display name from Vault so an
  // integrator sees a cluster they recognise rather than an id. Absent on a stored grant.
  cluster_name?: string | null;
  permissions: string[];  // read, write, admin
  projects: string[];
  // Reported, never sent back: false when the registration the grant was given for has ended
  // (the cluster was removed, or its id registered again), so it reaches nothing.
  registered?: boolean;
  // A paused grant whose id is registered again: its owner can grant it to that registration.
  rebindable?: boolean;
}

export interface ExternalUserMapping {
  external_user_id: string;
  external_email: string;
  external_name?: string | null;
  orcastra_identity_id?: string | null;
  permissions: ClusterPermission[];
  created_at: string;
  updated_at: string;
}

export interface APIKeyInfo {
  id: string;
  name: string;
  app_name: string;
  app_type: string;
  // null marks a legacy key issued before capabilities existed. It keeps unrestricted access
  // to the external router, so the UI flags it instead of showing "no access".
  capabilities?: string[] | null;
  created_at: string;
  expires_at?: string | null;
  // Both derived server-side from expires_at on every read, never stored. `is_expired` is
  // what a client branches on; `expiry_state` is what the card renders, including "expiring".
  is_expired?: boolean;
  expiry_state?: "never" | "active" | "expiring" | "expired";
  is_active: boolean;
  is_revoked: boolean;
  last_used_at?: string | null;
  cluster_permissions: ClusterPermission[];
  user_mappings_count: number;
  // An add-on installation issued this key and owns its grant, so it is rotated and rescoped from
  // the installation rather than from the key card.
  is_add_on_credential?: boolean;
  // The active OrcaHub organizations this key owns. Only the owner syncs them, so ending this key
  // freezes them. null means the count could not be read, which is not the same as owning none.
  owned_organization_count?: number | null;
  // The slugs this caller may see, at most 20. The rest are counted in the hidden count.
  owned_organization_slugs?: string[];
  owned_organization_hidden_count?: number;
  // Of those, the ones no other key co-owns: ending this key would freeze these. null: not read.
  sole_owned_organization_count?: number | null;
}

/** The structured refusal a revoke, delete or sync capability withdrawal of an owner key answers with. */
export interface KeyOwnsOrganizationsDetail {
  error: "key_owns_organizations";
  action: "revoke" | "delete" | "capabilities" | "uninstall";
  message: string;
  api_key_id: string;
  organization_count: number;
  organization_slugs: string[];
  hidden_organization_count: number;
  remedies: string[];
  // With several owner keys allowed: the organizations another owner key keeps serving.
  co_owned_organization_count?: number;
}

/**
 * The 409 a capability edit answers when it would withdraw tenant.provision from a key that owns
 * organizations. Not a refusal: the same request with `force: true` goes through.
 */
export interface ProvisioningWouldStopDetail {
  error: "provisioning_would_stop";
  action: "capabilities";
  capability: string;
  message: string;
  consequence: string;
  api_key_id: string;
  organization_count: number;
  organization_slugs: string[];
  hidden_organization_count: number;
  proceed: string;
}

export interface APIKeyCapabilitiesRequest {
  capabilities: string[];
  // Withdraw tenant.provision from a key that owns organizations after the 409 asked.
  force?: boolean;
}

export interface APIKeyCreateRequest {
  name: string;
  app_name: string;
  app_type?: string;
  // Omit to take the application type's defaults. An empty array is rejected by the API.
  capabilities?: string[];
  cluster_permissions: ClusterPermission[];
  expire_days?: number | null;
}

export interface APIKeyValidateRequest {
  api_key_id: string;
  api_key_secret: string;
}

export interface APIKeyValidateResponse {
  valid: boolean;
  app_name?: string | null;
  app_type?: string | null;
  // null means a legacy key issued before capabilities existed, which is unrestricted.
  capabilities?: string[] | null;
  cluster_permissions: ClusterPermission[];
  error?: string | null;
}

export interface CapabilityOption {
  name: string;
  description: string;
  // Needs an explicit decision rather than an application-type default; the picker marks these.
  elevated: boolean;
  // Sent by the server because the reasons differ: some elevated capabilities write access
  // control, others reach inside a guest.
  elevated_reason?: string | null;
  // Never seeded by an application type and never inherited by a legacy key, so the form
  // calls it out.
  never_inherited?: boolean;
}

export interface ApplicationTypeOption {
  name: string;
  default_capabilities: string[];
}

export interface CapabilityVocabularyResponse {
  capabilities: CapabilityOption[];
  application_types: ApplicationTypeOption[];
}

export interface APIKeyCreateResponse {
  api_key: APIKeyInfo;
  api_key_id: string;
  api_key_secret: string;
  /** Rotation only: a stored callback URL was dropped. Null on create. */
  callback_url_cleared?: boolean | null;
}

export interface APIKeyListResponse {
  total: number;
  active: number;
  revoked: number;
  // Expired keys are counted here, never in `active`.
  expired?: number;
  keys: APIKeyInfo[];
}

export interface UserMappingRequest {
  external_user_id: string;
  external_email: string;
  external_name?: string;
  cluster_permissions: ClusterPermission[];
}

export interface AvailableCluster {
  /** Cluster id. The exact value a grant stores as cluster_id. */
  id: string;
  /** Display name, falling back to the id. */
  name: string;
  endpoint: string | null;
  server_type: string | null;
  /**
   * Connection status, or absent when reachability could not be established.
   *
   * Absent does not mean offline. A picker shows no marking for it, so one slow probe does not
   * paint the fleet dead.
   */
  status?: ClusterStatus | null;
  reason_code?: AvailabilityReason | null;
  reason?: string | null;
  checked_at?: string | null;
  /** Tri-state, mirroring `status`: true, false, or null when there is nothing to judge. */
  available?: boolean | null;
}

export interface AvailableClustersResponse {
  clusters: AvailableCluster[];
}

// ============================================
// Tag System Types
// ============================================

export interface TagCategory {
  id: number;
  prefix: string;
  name: string;
  description: string | null;
  color: string;
  icon: string;
  sort_order: number;
  is_active: boolean;
  is_system: boolean;
  created_at: string;
  updated_at: string;
  tag_count: number;
}

export interface TagCategoryCreate {
  prefix: string;
  name: string;
  description?: string | null;
  color?: string;
  icon?: string;
  sort_order?: number;
  is_active?: boolean;
}

export interface TagCategoryUpdate {
  name?: string;
  description?: string | null;
  color?: string;
  icon?: string;
  sort_order?: number;
  is_active?: boolean;
}

export interface Tag {
  id: number;
  name: string;
  display_name: string | null;
  description: string | null;
  color: string;
  category_id: number | null;
  category: TagCategory | null;
  is_system: boolean;
  usage_count: number;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface TagCreate {
  name: string;
  display_name?: string | null;
  description?: string | null;
  color?: string | null;
  category_id?: number | null;
}

export interface TagUpdate {
  display_name?: string | null;
  description?: string | null;
  color?: string | null;
  category_id?: number | null;
}

export interface TagGrouped {
  location: string[];
  region: string[];
  vendor: string[];
  ownership: string[];
  environment: string[];
  application: string[];
  sla: string[];
  cost_center: string[];
  other: string[];
}

export interface ResourceTagsResponse {
  resource_type: string;
  resource_id: string;
  resource_host: string | null;
  resource_project: string | null;
  tags: string[];
  grouped: TagGrouped;
}

export interface BulkTagAssignRequest {
  tags: string[];
  resource_type?: string;
  resource_id?: string;
  resource_host?: string | null;
  resource_project?: string | null;
}

export interface BulkTagAssignResponse {
  success: boolean;
  message: string;
  assigned_tags: string[];
  failed_tags: string[];
  synced_to_lxd: boolean;
}

export interface TagListResponse {
  tags: Tag[];
  total: number;
  categories: TagCategory[];
}

export interface TagStatistics {
  tag_name: string;
  display_name: string | null;
  category: string | null;
  color: string;
  node_count: number;
  project_count: number;
  instance_count: number;
  total_usage: number;
}

export interface TagStatsResponse {
  total_tags: number;
  total_assignments: number;
  categories: TagCategory[];
  top_tags: TagStatistics[];
  tags_by_category: Record<string, number>;
}

export interface UserTagVisibilitySettings {
  visibility_mode: "all" | "whitelist" | "blacklist";
  visible_categories: string[];
  visible_tags: string[];
  hidden_categories: string[];
  hidden_tags: string[];
  default_filter_tags: string[];
}

export interface UserTagVisibilityResponse extends UserTagVisibilitySettings {
  user_id: string;
  updated_at: string;
}

// Tag category prefix to human-readable name mapping
export const TAG_CATEGORY_PREFIXES: Record<string, { name: string; color: string; icon: string }> = {
  "loc_": { name: "Location", color: "#3b82f6", icon: "map-pin" },
  "reg_": { name: "Region", color: "#06b6d4", icon: "globe" },
  "vend_": { name: "Vendor", color: "#8b5cf6", icon: "building" },
  "own_": { name: "Ownership", color: "#f59e0b", icon: "user-check" },
  "env_": { name: "Environment", color: "#10b981", icon: "layers" },
  "app_": { name: "Application", color: "#ec4899", icon: "package" },
  "sla_": { name: "SLA Level", color: "#ef4444", icon: "shield-check" },
  "cost_": { name: "Cost Center", color: "#84cc16", icon: "wallet" },
};

export function classifyTag(tag: string): { prefix: string; value: string; category: string } {
  const knownPrefixes = ["loc_", "reg_", "vend_", "own_", "env_", "app_", "sla_", "cost_"];
  
  for (const prefix of knownPrefixes) {
    if (tag.startsWith(prefix)) {
      const categoryInfo = TAG_CATEGORY_PREFIXES[prefix];
      return {
        prefix,
        value: tag.slice(prefix.length),
        category: categoryInfo?.name || "Unknown",
      };
    }
  }
  
  return { prefix: "", value: tag, category: "Other" };
}

export function getTagDisplayName(tag: string): string {
  const { value } = classifyTag(tag);
  return value.replace(/-/g, " ").replace(/_/g, " ").split(" ")
    .map(word => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

export function getTagColor(tag: string): string {
  const { prefix } = classifyTag(tag);
  if (prefix && TAG_CATEGORY_PREFIXES[prefix]) {
    return TAG_CATEGORY_PREFIXES[prefix].color;
  }
  return "#6b7280"; // Gray for uncategorized
}

export function groupTags(tags: string[]): TagGrouped {
  const grouped: TagGrouped = {
    location: [],
    region: [],
    vendor: [],
    ownership: [],
    environment: [],
    application: [],
    sla: [],
    cost_center: [],
    other: [],
  };

  const prefixToCategory: Record<string, keyof TagGrouped> = {
    "loc_": "location",
    "reg_": "region",
    "vend_": "vendor",
    "own_": "ownership",
    "env_": "environment",
    "app_": "application",
    "sla_": "sla",
    "cost_": "cost_center",
  };

  for (const tag of tags) {
    const { prefix, value } = classifyTag(tag);
    const category = prefixToCategory[prefix];
    
    if (category) {
      grouped[category].push(value);
    } else {
      grouped.other.push(tag);
    }
  }

  return grouped;
}

// ==================== Regions / Geo Types ====================

export interface GeoLocation {
  region_id: string;
  region_name: string;
  country_code: string;
  country_name: string;
  city: string;
  latitude: number;
  longitude: number;
  timezone: string;
  continent: string;
  facility_name?: string;
  facility_provider?: string;
  // Set for an Indonesian kabupaten or kota; region_name is the short form ("Bogor (Regency)")
  province?: string;
  admin_code?: string;
  official_name?: string;
}

export interface ClusterGeoInfo extends ClusterInfo {
  location?: GeoLocation;
}

// Extended hardware info for regions page
export interface ExtendedHardwareInfo {
  // CPU details
  cpu_total: number;
  cpu_sockets: number;
  cpu_architecture: string;
  cpu_vendor?: string;  // Intel, AMD, Apple, ARM
  cpu_model?: string;   // ex; "Intel Xeon Gold 6248"
  
  // Memory
  memory_total: number;
  memory_used: number;
  
  // GPU
  /** Compute GPUs: sellable capacity, display controllers excluded. */
  gpu_total: number;
  /** Every DRM card detected, display controllers included. */
  gpu_cards_total?: number;
  gpu_integrated_total?: number;
  gpu_vendors: string[];
  gpu_models: string[];
  
  // Storage
  storage_total: number;
  storage_used: number;
  storage_types: string[];  // ex; ["NVMe", "SATA", "SSD"]
  storage_drivers: string[];  // ex; ["zfs", "btrfs", "ceph"]
  
  // Network
  network_interfaces?: string[];
}

export interface RegionSummary {
  region_id: string;
  region_name: string;
  country_code: string;
  country_name: string;
  city: string;
  latitude: number;
  longitude: number;
  continent: string;
  province?: string;
  facility_name?: string;
  facility_provider?: string;
  
  // Aggregated stats
  node_count: number;
  instance_count: number;
  instance_running: number;
  
  // Hardware summary (aggregated from all clusters). Null for a Tenant: hardware inventory is
  // Partner and above, the same line GET /nodes draws.
  hardware: ExtendedHardwareInfo | null;
  
  // Cluster details
  nodes: Array<{
    cluster_id: string;
    display_name: string;
    status: ClusterStatus;
    node_type?: string | null;
    hardware: ExtendedHardwareInfo | null;
  }>;
}

export interface RegionsOverviewResponse {
  regions: RegionSummary[];
  total_nodes: number;
  total_instances: number;
  // The hardware totals are null for a Tenant, never 0.
  total_cpu: number | null;
  total_memory: number | null;
  total_storage: number | null;
  total_gpu: number | null;
  total_gpu_cards?: number | null;
  total_gpu_integrated?: number | null;
}

// Cluster location update
export interface ClusterLocationUpdateRequest {
  location: GeoLocation;
}

export interface ClusterLocationUpdateResponse {
  success: boolean;
  cluster_id: string;
  message: string;
  location: GeoLocation;
}

// ── Organization types ──

export interface Organization {
  // important: a number on the wire (OrgResponse.id is an int). Coerce with String() at any UI
  // boundary that compares by value: a Radix Select whose items carry `String(id)` never
  // matches the raw number and shows its placeholder.
  id: number;
  name: string;
  slug: string;
  description: string | null;
  created_by: string;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  member_count: number;
  cluster_count: number;
  // Whether the CALLER belongs to this organization. An Admin's list is every active
  // organization, so this is what separates "yours" from "a customer's".
  is_member: boolean;
}

export type OwnerKeyState =
  | "active"
  | "expiring"
  | "expired"
  | "revoked"
  | "inactive"
  | "missing"
  | "unknown"
  | "unclaimed";

/** An organization synced from an external app (OrcaHub). */
export interface IntegrationOrganization {
  id: number;
  name: string;
  slug: string;
  description: string | null;
  source: string;
  external_id: string | null;
  api_key_id: string | null;
  app_name: string | null;
  created_at: string | null;
  updated_at: string | null;
  // The owner key as it stands now. Only the owner syncs the organization, updates its members
  // and policies, and provisions tenant access for it. Null for a caller who is neither an
  // administrator nor one of the organization's partners.
  owner_key_name?: string | null;
  owner_key_state?: OwnerKeyState | null;
  owner_key_expires_at?: string | null;
  owner_key_expiry_state?: "never" | "active" | "expiring" | "expired" | null;
  cluster_ids?: string[];
  // How each binding came to be (see ClusterBindingKind).
  cluster_bindings?: ClusterBindingEntry[];
  // Whether this caller may bind and unbind clusters here: an administrator, or a partner who runs
  // the organization. Each bind is still checked per cluster.
  can_manage_clusters?: boolean;
  // INTEGRATION_MULTI_OWNER_ENABLED: the Owner Keys action exists only while it is on.
  owner_sets_enabled?: boolean;
  // Every key in the owner set, primary first. Empty when the caller may not see the owner keys.
  owner_keys?: OwnerKeyEntry[];
}

/**
 * registered: a partner of the organization registered the cluster. granted: an administrator
 * bound it. purchase: provisioning bound it for a sale. bound: neither recorded (a local
 * organization, or a bind made before 1.0.1).
 */
export type ClusterBindingKind = "registered" | "granted" | "purchase" | "bound";

export interface ClusterBindingEntry {
  cluster_id: string;
  kind: ClusterBindingKind;
  // For a purchase: active, read_only (its paid term is over, retention runs) or ended.
  purchase_phase?: PurchasePhase | null;
  access_ends_at?: string | null;
}

export type PurchasePhase = "active" | "read_only" | "ended";

/** What ending a purchase removes, or removed. Never an instance, a project or data. */
export interface PurchaseEnd {
  cluster_id: string;
  organization_id: number;
  phase: PurchasePhase;
  access_ends_at?: string | null;
  projects: string[];
  people: string[];
  rules: number;
  policies: number;
  // The other organizations on the cluster whose limits there are lifted.
  organizations_freed: string[];
}

/** What binding a cluster to an organization would change. Nothing is written to read it. */
export interface ClusterBindPreview {
  cluster_id: string;
  organization_id: number;
  allowed: boolean;
  refusal?: string | null;
  binding_kind?: "registered" | "granted" | null;
  already_bound?: boolean | null;
  several_organizations_before?: boolean | null;
  several_organizations_after?: boolean | null;
  holders_lose_whole_cluster_tools?: boolean | null;
  organizations_on_cluster?: { id: number; name: string }[] | null;
  share_audit?: { safe: boolean | null; complete: boolean; findings: { scope: string; code: string; field: string; count: number }[] } | null;
  notes?: string[];
}

// One key in a synced organization's owner set. Any of them may sync the organization, update its
// members and policies and provision tenant access; the primary is the one OrcaHub callbacks use.
export interface OwnerKeyEntry {
  api_key_id: string;
  name: string | null;
  state: OwnerKeyState;
  expires_at: string | null;
  is_primary: boolean;
  added_at: string | null;
  added_via: string | null;
}

export interface OwnerKeyChangeRequest {
  api_key_id: string;
  reason: string;
}

export interface OwnerSetResponse {
  organization_id: number;
  organization_slug: string;
  external_id: string | null;
  primary_key_id: string | null;
  owner_key_ids: string[];
  changed: boolean;
}

export interface OwnerKeyTransferRequest {
  api_key_id: string;
  reason: string;
}

export interface OwnerKeyTransferResponse {
  organization_id: number;
  organization_slug: string;
  external_id: string | null;
  previous_api_key_id: string | null;
  previous_key_state: OwnerKeyState;
  api_key_id: string;
  api_key_name: string | null;
  app_name: string | null;
  changed: boolean;
  uncovered_cluster_ids: string[];
  claimed_organization_count: number;
}

export interface OrganizationCreateRequest {
  name: string;
  description?: string;
}

export interface OrganizationUpdateRequest {
  name?: string;
  description?: string;
  is_active?: boolean;
}

export interface OrganizationMember {
  id: string;
  organization_id: string;
  user_email: string;
  role: string;
  invited_by: string;
  joined_at: string;
}

export interface OrganizationCluster {
  id: number;
  organization_id: number;
  cluster_id: string;
  registered_by: string | null;
  granted_by?: string | null;
}

// ── User Groups types ──

export type UserGroupRole = "admin" | "partner" | "tenant";

export interface UserGroupOrganization {
  id: number;
  name: string;
  slug: string;
  /** This person's role in this organization; `role` on the entry is the highest of them. */
  role: UserGroupRole;
}

export interface UserGroupEntry {
  user_email: string;
  role: UserGroupRole;
  organizations: UserGroupOrganization[];
  /** Administrator only: the address's latest recorded sign-in; null when none, or for a Partner. */
  last_sign_in_at?: string | null;
}

export interface UserGroupAssignRequest {
  user_email: string;
  role: UserGroupRole;
  organization_id?: number;
}

export interface UserGroupAssignResponse {
  user_email: string;
  role: UserGroupRole;
  organization_id: number | null;
  authentik_synced: boolean;
  /** What OrcaHub did not do with this change, or null. */
  orcahub_note: string | null;
}

/** Somebody who lost access and whose API keys or cluster certificates have not all ended (GET /user-groups/ended-access). */
export interface EndedAccessEntry {
  user_email: string;
  organization_id: number | null;
  organization_name: string | null;
  /** waiting: still being ended, and `reason` names what does not answer. kept: `keys` need a new secret. */
  state: "waiting" | "kept";
  reason: string | null;
  clusters: string[];
  keys: string[];
  requested_at: string;
}

/** A person removed here: OrcaHub has not taken the removal yet (`waiting`), or will not (`refused`). */
export interface MemberRemovalEntry {
  user_email: string;
  organization_id: number;
  organization_name: string;
  state: "waiting" | "refused";
  requested_at: string;
}

/** `kept` names the OrcaHub-synced organizations whose partner row only an admin may remove. */
export interface UserGroupRemoveResponse {
  detail: string;
  kept: string[];
  orcahub_note: string | null;
}

export interface AuthentikSyncStatus {
  authentik_configured: boolean;
  authentik_reachable: boolean;
  groups_exist: boolean;
  details: string;
}

// ========== Tenant Access Policy Types (ACL) ==========

/** Valid permission types for tenant policies */
export type TenantPermission = "view" | "operate" | "console" | "snapshot" | "file_transfer" | "rebuild";

export const TENANT_PERMISSION_LABELS: Record<TenantPermission, string> = {
  view: "View",
  operate: "Operate (Start/Stop/Restart)",
  console: "Console & Terminal",
  snapshot: "Snapshots",
  file_transfer: "File Transfer",
  rebuild: "Rebuild",
};

export const TENANT_PERMISSION_DESCRIPTIONS: Record<TenantPermission, string> = {
  view: "See resources in dashboards and monitoring",
  operate: "Start, stop, restart, freeze/unfreeze VMs",
  console: "Open graphical console or terminal to VM",
  snapshot: "Create, restore, and delete snapshots",
  file_transfer: "Browse, change, upload and download files in the instance, as root",
  rebuild: "Reinstall the instance from an image, erasing its root disk. Needs View and Operate; cloud-init also needs Console",
};

export const ALL_TENANT_PERMISSIONS: TenantPermission[] = [
  "view", "operate", "console", "snapshot", "file_transfer", "rebuild",
];

/** A grant that only works with others beside it: the server checks all of them (core/instance_access.py). */
export const TENANT_PERMISSION_REQUIRES: Partial<Record<TenantPermission, TenantPermission[]>> = {
  rebuild: ["view", "operate"],
};

export interface PolicyRule {
  id?: number;
  cluster_id: string;
  project_name: string;
  instance_name: string;
  permissions: TenantPermission[];
}

export interface AccessPolicy {
  id: number;
  organization_id: number;
  name: string;
  description?: string | null;
  is_default: boolean;
  source: string;
  external_id?: string | null;
  created_by: string;
  created_at: string;
  updated_at: string;
  rules: PolicyRule[];
  assignments_count: number;
  /** The paid term the policy stands for (backend core/tenant_term.py); absent on older backends. */
  term_ended_at?: string | null;
  access_ends_at?: string | null;
  phase?: "active" | "ending" | "read_only" | "ended";
  phase_inferred?: boolean;
}

/** A rule the audit found naming a project or instance that is gone (GET /tenant-access/orphan-rules). */
export interface OrphanRule {
  rule_id: number;
  policy_id: number;
  policy_name: string;
  organization_id: number;
  organization_name: string;
  cluster_id: string;
  project_name: string;
  instance_name: string;
  first_missing_at: string;
  reported_at: string;
}

export interface OrphanRuleList {
  rules: OrphanRule[];
  total: number;
}

export interface PolicyListResponse {
  policies: AccessPolicy[];
  total: number;
}

export interface PolicyCreateRequest {
  name: string;
  description?: string;
  organization_id: number;
  is_default?: boolean;
  rules: Omit<PolicyRule, "id">[];
}

export interface PolicyUpdateRequest {
  name?: string;
  description?: string;
  is_default?: boolean;
  rules?: Omit<PolicyRule, "id">[];
}

export interface PolicyAssignment {
  id: number;
  policy_id: number;
  policy_name: string;
  org_member_id: number;
  user_email: string;
  organization_id: number;
  organization_name: string;
  assigned_by: string;
  assigned_at: string;
  expires_at?: string | null;
  source: string;
}

export interface AssignmentListResponse {
  assignments: PolicyAssignment[];
  total: number;
}

export interface AssignmentCreateRequest {
  policy_id: number;
  user_email: string;
  organization_id: number;
  expires_at?: string | null;
}

export interface ResolvedAccess {
  cluster_id: string;
  project_name: string;
  instance_name: string;
  permissions: TenantPermission[];
  policy_name: string;
  /** The policy's paid term ended, so `permissions` is narrowed to viewing (backend core/tenant_term.py). */
  read_only?: boolean;
  term_ended_at?: string | null;
  access_ends_at?: string | null;
}

export interface MyAccessResponse {
  access: ResolvedAccess[];
  total_clusters: number;
  total_rules: number;
}

// ============================================
// Add-ons (extensions)
// ============================================

/** One configuration field an add-on declares. A closed vocabulary the dashboard renders itself. */
export interface ExtensionSettingField {
  key: string;
  type: "string" | "secret" | "integer" | "boolean" | "enum" | "url";
  label: string;
  help?: string | null;
  required?: boolean;
  default?: unknown;
  options?: string[] | null;
  min?: number | null;
  max?: number | null;
}

/**
 * One requested capability, with the server's own reason for marking it.
 *
 * `elevated_reason` is nullable and differs per capability, so the UI shows the server's text
 * instead of one fixed label.
 */
export interface ExtensionCapabilityInfo {
  name: string;
  description: string;
  elevated: boolean;
  elevated_reason?: string | null;
  reaches_inside_a_guest: boolean;
}

export interface ExtensionVocabulary {
  capabilities: ExtensionCapabilityInfo[];
  events: Array<{ name: string; description: string }>;
  setting_types: Array<{ name: string; description: string }>;
}

/**
 * A manifest as an author submits it.
 *
 * Mirrors the server's `ExtensionManifest`. Not a partial: publishing a new version sends the
 * whole document, so an operator approves the full request rather than a diff.
 */
export interface ExtensionManifestInput {
  slug: string;
  name: string;
  publisher: string;
  version: string;
  description?: string;
  homepage_url?: string;
  support_url?: string;
  capabilities: string[];
  scope: {
    permission: "read" | "write" | "admin";
    clusters: "all" | "selected";
    projects: "all" | "selected";
  };
  settings?: Array<Record<string, unknown>>;
  webhook_url?: string;
  webhook_events?: string[];
}

/** What a PATCH may change. Never the slug, never the version, never what is asked for. */
export interface ExtensionUpdateInput {
  name?: string;
  description?: string;
  homepage_url?: string;
  support_url?: string;
  status?: ExtensionDetail["status"];
}

export interface ExtensionDetail {
  id: number;
  slug: string;
  name: string;
  publisher: string;
  version: string;
  status: "draft" | "published" | "deprecated" | "disabled";
  description?: string | null;
  homepage_url?: string | null;
  support_url?: string | null;
  owner_email: string;
  requested_capabilities: string[];
  requested_scope: Record<string, unknown>;
  settings_schema?: ExtensionSettingField[] | null;
  default_webhook_url?: string | null;
  default_webhook_events?: string[] | null;
  manifest_digest: string;
  created_at: string;
  updated_at: string;
}

/** An organization whose add-ons the caller may install and manage (GET /extensions/manageable-organizations). */
export interface ManageableOrganization {
  id: number;
  name: string;
  slug: string;
}

/** The consent screen's source of truth. Every field here was computed by the server. */
export interface ExtensionInstallPreview {
  extension: ExtensionDetail;
  organization_id: number;
  organization_slug: string;
  capabilities: ExtensionCapabilityInfo[];
  /** Asked for and inside the installer's own scope. Never recomputed in the browser. */
  grantable_cluster_ids: string[];
  /** Asked for and outside the installer's own scope, so the screen can say so. */
  refused_cluster_ids: string[];
  requested_scope: Record<string, unknown>;
  settings_schema: ExtensionSettingField[];
  manifest_digest: string;
  version: string;
}

export interface ExtensionInstallRequest {
  organization_id: number;
  consent: {
    version: string;
    manifest_digest: string;
    accepted_capabilities: string[];
  };
  capabilities: string[];
  cluster_permissions: ClusterPermission[];
  settings?: Record<string, unknown> | null;
}

export type ExtensionInstallStatus = "active" | "suspended" | "revoked";

export interface ExtensionInstall {
  id: number;
  extension_id: number;
  extension_slug: string;
  extension_name: string;
  /** The version this installation consented to; see available_version for anything newer. */
  extension_version: string;
  /** Set only when the add-on has moved on, so the gap is visible to whoever must approve it. */
  available_version?: string | null;
  organization_id: number;
  organization_slug?: string | null;
  status: ExtensionInstallStatus;
  /**
   * Always a list. `null` on an APIKeyInfo means a legacy key that grants everything; an
   * installation never produces one.
   */
  granted_capabilities: string[];
  granted_scope: ClusterPermission[];
  settings: Record<string, unknown>;
  /** The NAMES of secret fields that hold a value. Never the values. */
  configured_secrets: string[];
  api_key_id: string;
  credential_generation: number;
  consent_version: string;
  consented_at: string;
  installed_by: string;
  suspended_at?: string | null;
  suspended_by?: string | null;
  suspend_reason?: string | null;
  /** Credential health. `credential_readable` false means the key could not be read, which is a
   *  different thing from a credential that has never been used. */
  credential_last_used_at?: string | null;
  credential_expires_at?: string | null;
  credential_readable?: boolean;
  created_at: string;
  updated_at: string;
}

/** The one response that carries secrets. Shown once and never readable again. */
export interface ExtensionInstallResponse {
  install: ExtensionInstall;
  api_key_id: string;
  api_key_secret: string;
  webhook_signing_secret: string;
}

export type WebhookSubscriptionStatus =
  | "pending_verification"
  | "active"
  | "suspended"
  | "disabled";

export interface WebhookSubscriptionRequest {
  endpoint_url: string;
  event_types: string[];
}

export interface WebhookSubscription {
  id: number;
  installation_id: number;
  endpoint_url: string;
  event_types: string[];
  status: WebhookSubscriptionStatus;
  /** A short hash, so two secrets can be told apart without either being shown. */
  secret_fingerprint: string;
  verified_at?: string | null;
  consecutive_failures: number;
  last_success_at?: string | null;
  last_failure_at?: string | null;
  last_failure_reason?: string | null;
  suspended_reason?: string | null;
}

export interface WebhookSecretResponse {
  subscription_id: number;
  signing_secret: string;
  secret_fingerprint: string;
}

export type WebhookDeliveryState =
  | "pending"
  | "inflight"
  | "delivered"
  | "failed"
  | "dead"
  | "dropped";

export interface WebhookDelivery {
  id: number;
  subscription_id: number;
  /** Stable across every attempt. This is what a receiver dedupes on. */
  event_id: string;
  event_type: string;
  state: WebhookDeliveryState;
  attempt: number;
  response_status?: number | null;
  response_ms?: number | null;
  response_excerpt?: string | null;
  last_error?: string | null;
  next_attempt_at?: string | null;
  created_at: string;
  payload?: Record<string, unknown>;
}

/**
 * One page of the delivery log. `total` matches the state filter in force (what the pager divides
 * by); `counts` covers every delivery on the installation and ignores the filter, for the health
 * panel. Neither can be computed from one capped page.
 */
export interface WebhookDeliveryPage {
  deliveries: WebhookDelivery[];
  total: number;
  counts: Partial<Record<WebhookDeliveryState, number>>;
  limit: number;
  offset: number;
  has_more: boolean;
}

// Whether an organization permits an AI agent to see and drive its guests' desktops.
//
// Screen capture (`enabled`), keyboard and pointer, the clipboard and guest access are separate
// consents: the clipboard is the easiest exfiltration path on this surface, and guest access is
// root inside the container.
export interface DesktopControlPolicy {
  organization_id: number;
  enabled: boolean;
  allow_input: boolean;
  allow_clipboard: boolean;
  allow_guest_access: boolean;
}

export interface DesktopControlPolicyRequest {
  enabled: boolean;
  allow_input: boolean;
  allow_clipboard: boolean;
  allow_guest_access: boolean;
}

// ========== Snapshot Types ==========
// Operator snapshots, distinct from the snapshots an upstream product meters. Anything this
// console creates is prefixed `ops-` and carries an expiry; `operator_managed` reports that,
// so the UI does not re-derive the rule.

export interface SnapshotInfo {
  name: string;
  source_name: string;
  /** RFC3339. Null when the storage driver did not report one. */
  created_at?: string | null;
  /** RFC3339. Null means the snapshot never expires, which only upstream-managed ones do. */
  expires_at?: string | null;
  /** Guest memory captured. Needs CRIU on the host. */
  stateful?: boolean | null;
  /** Bytes. Driver-dependent: a dir pool reports the full copy, zfs reports the delta. */
  size?: number | null;
  architecture?: string | null;
  /** True when this console created it, identified by the ops- prefix. */
  operator_managed: boolean;
  /**
   * Who made it: `operator` through this console, `manual` by hand on the host, `upstream` in
   * the metered product's reserved namespaces. Optional so an older backend does not break
   * typing; the console degrades closed when it is absent rather than assuming the
   * most permissive class.
   */
  origin?: "operator" | "manual" | "upstream";
  /**
   * Whether this read obtained a size for the instance. False and a null `size` mean it did
   * not (the holder cap, the deadline or a failed read); true and a null `size` mean it did
   * and the storage driver reported nothing. Rendering both as one placeholder presents an
   * absent measurement as a small value.
   */
  size_measured?: boolean;
  /** Present only on the fleet listing. */
  host?: string;
  project?: string;
  source_status?: string | null;
  /**
   * Whether the SOURCE instance carries an upstream snapshot schedule. Fleet listing only: the
   * row actions need it to offer the billing acknowledgement the backend requires before a
   * delete or restore.
   */
  source_externally_managed?: boolean;
  source_schedule?: string | null;
  source_expiry?: string | null;
}

export type ScheduleFrequency = "every_6_hours" | "every_12_hours" | "daily" | "weekly";

/**
 * A recurring snapshot this console owns.
 *
 * `state` is the stored active/paused only. A failing schedule is still active; the console
 * derives that label from `consecutive_failures`.
 */
export interface SnapshotSchedule {
  id: number;
  host: string;
  project: string;
  instance_name: string;
  label: string;
  frequency: ScheduleFrequency;
  hour_utc: number;
  minute_utc: number;
  weekday: number | null;
  /** One sentence naming when this fires, composed server side so a log and a screen agree. */
  summary: string;
  keep_last: number;
  expiry_days: number;
  state: "active" | "paused";
  paused_reason: string | null;
  next_run_at: string | null;
  last_run_at: string | null;
  last_snapshot_name: string | null;
  last_error: string | null;
  consecutive_failures: number;
  missed_runs: number;
  created_by: string;
  created_at: string | null;
  updated_at: string | null;
  /** Its project or organization is gone, so it can never run again and may only be deleted. */
  removal_only?: boolean;
}

export interface SnapshotScheduleListResponse {
  total: number;
  items: SnapshotSchedule[];
}

export interface SnapshotScheduleActionResponse {
  success: boolean;
  message: string;
  schedule?: SnapshotSchedule | null;
}

export interface SnapshotScheduleCreateRequest {
  host: string;
  project: string;
  instance_name: string;
  label: string;
  frequency: ScheduleFrequency;
  hour_utc: number;
  minute_utc: number;
  weekday?: number | null;
  keep_last: number;
  expiry_days: number;
}

export type SnapshotScheduleUpdateRequest = Partial<
  Pick<
    SnapshotScheduleCreateRequest,
    "label" | "frequency" | "hour_utc" | "minute_utc" | "weekday" | "keep_last" | "expiry_days"
  >
>;

/** The LXD-native schedule on a source. Read only here: it belongs to the upstream product. */
export interface SnapshotPolicy {
  schedule?: string | null;
  schedule_stopped?: string | null;
  expiry?: string | null;
  pattern?: string | null;
  /** A timer other than this console creates snapshots on this source. */
  externally_managed: boolean;
}

export interface SnapshotListResponse {
  total: number;
  items: SnapshotInfo[];
  policy: SnapshotPolicy;
}

/** How many snapshot sizes a fleet read obtained (see `size_measurement`). */
export type SizeMeasurement = "measured" | "partial" | "skipped";

export interface FleetSnapshotListResponse {
  total: number;
  items: SnapshotInfo[];
  /** Clusters in scope that could not be read. Distinguishes an empty fleet from an unread one. */
  unreachable_nodes: string[];
  /** Clusters that answered. None answering while rows are expected means an outage. */
  queried_nodes?: string[];
  /** Answered, but not for every project they hold. Their rows ARE present, unlike unreachable. */
  partial_nodes?: string[];
  /** Why each cluster in those two lists is short. Empty for Tenant callers. */
  node_errors?: Record<string, string>;
  /** The server-side row cap was reached, so some snapshots are not in `items`. */
  truncated?: boolean;
  /**
   * Sizes are a bounded second read per visible snapshot-holding instance. `measured`: every one
   * was read, from cache or live. `partial`: some were not, because of the holder caps, the
   * deadline, a failed read or a cluster whose size phase failed. `skipped`: none could be.
   */
  size_measurement?: SizeMeasurement;
  /** Distinct (cluster, project, instance) holders whose sizes were read. Absent on an older backend. */
  measured_instances?: number;
  /** Distinct holders whose sizes were not read on this request. Absent on an older backend. */
  unmeasured_instances?: number;
}

export interface SnapshotCreateRequest {
  host: string;
  project: string;
  label: string;
  expiry_days?: number;
  stateful?: boolean;
  /** Required when the source carries an externally managed schedule. */
  reason?: string;
  /** Proceed on a source whose snapshots are billed elsewhere. Needs a reason with it. */
  acknowledge_billing_impact?: boolean;
}

/** A create can be accepted before the cluster has confirmed the restore point exists. */
export interface SnapshotCreateResponse {
  success: boolean;
  status: "succeeded" | "pending";
  instance_name: string;
  snapshot: string;
  /** Required by the backend when status is pending. */
  operation_id?: string | null;
  message: string;
}

export interface SnapshotRestoreRequest {
  host: string;
  project: string;
  confirm_name: string;
  safety_snapshot?: boolean;
  reason?: string;
  acknowledge_billing_impact?: boolean;
  /** Proceed on a snapshot the upstream product owns. Requires a reason. */
  acknowledge_upstream_snapshot?: boolean;
}

/** The refusal body when a source's snapshots are metered by another product. */
export interface BillingImpactRefusal {
  error: "billing_impact_acknowledgement_required";
  message: string;
  instance: string;
  schedule?: string | null;
  expiry?: string | null;
  acknowledge_field: string;
  reason_field: string;
}

/** What a restore of one snapshot can do on the instance's storage, read before it runs. */
export interface SnapshotRestorePlan {
  storage_driver: string | null;
  /** False when the storage cannot roll back to this snapshot (ZFS, with newer snapshots). */
  restorable: boolean;
  /** False when no safety snapshot can be kept through the restore (ZFS). */
  safety_snapshot_supported: boolean;
  newer_snapshots: string[];
  reason: string | null;
}

/** A snapshot operation's status, readable by the caller who started it. */
export interface SnapshotOperationStatus {
  status: string | null;
  status_code: number | null;
  err: string | null;
}

export interface SnapshotActionResponse {
  success: boolean;
  instance_name: string;
  snapshot: string;
  operation_id?: string | null;
  /** False when the cluster accepted the action and is still doing it. Absent on older backends. */
  settled?: boolean;
  message: string;
}
