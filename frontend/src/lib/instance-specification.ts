/**
 * An instance's specification in words, shared by the instances table and the detail dialog.
 * "Not reported" is its own answer: it never reads as unlimited, none or zero.
 */

import type { ByteFormat } from "@/lib/byte-format";
import { parseLimitsCpu, parseLxdSize } from "@/lib/lxd-limits";
import { formatVcpuCount, plural } from "@/lib/utils";
import type {
  InstanceEffective,
  InstanceResourceSpecification,
  InstanceRootDiskSpecification,
  VMInfo,
} from "@/types/api";

export const NOT_REPORTED = "Not reported";

export interface SpecificationText {
  value: string;
  note?: string;
}

type Devices = Pick<VMInfo, "devices" | "expanded_devices">;

/** The root disk by its path, as LXD finds it: a profile may name the device anything. */
export function rootDiskDevice(instance: Devices): [name: string, config: Record<string, string>] | null {
  for (const devices of [instance.expanded_devices, instance.devices]) {
    const found = Object.entries(devices ?? {}).find(
      ([, device]) => device?.type === "disk" && device.path === "/",
    );
    if (found) return found;
  }
  return null;
}

/** The root disk's size, or the pool default when none is set, and the pool it lives in. */
export function rootDiskLabel(instance: Devices, fmt: ByteFormat): { value: string; pool?: string } | null {
  const effective = rootDiskDevice(instance)?.[1];
  if (!effective) return null;
  const size = String(effective.size ?? "").trim();
  const pool = String(effective.pool ?? "").trim();
  return { value: size ? fmt.formatLxdSize(size) : "Pool default", pool: pool || undefined };
}

/**
 * Whether any NIC on this instance pins its own IPv4 instead of taking one from DHCP.
 *
 * Reads the instance's own devices and its expanded set, because the NIC usually comes from a
 * profile and only appears in the expanded view. An operator reconciling against an IPAM
 * catalogue needs to see which addresses are planned and which are only current.
 */
export function hasFixedAddress(instance: Devices): boolean {
  return [instance.expanded_devices, instance.devices].some((devices) =>
    Object.values(devices ?? {}).some((device) => device?.type === "nic" && !!device["ipv4.address"]),
  );
}

const SOURCE_NOTES: Record<string, string | undefined> = {
  explicit: "Set on this instance",
  inherited: "From a profile",
  default: "Hypervisor default",
};

function joined(...parts: (string | undefined)[]): string | undefined {
  return parts.filter(Boolean).join(" · ") || undefined;
}

export function cpuText(spec: InstanceResourceSpecification | undefined): SpecificationText {
  if (!spec || spec.source === "unknown") return { value: NOT_REPORTED };
  if (spec.source === "unlimited" || !spec.value) return { value: "No limit" };
  const source = SOURCE_NOTES[spec.source];
  const count = parseLimitsCpu(spec.value, 0);
  // A value this console cannot count is shown as the cluster holds it.
  if (count === 0) return { value: spec.value, note: source };
  return {
    value: formatVcpuCount(count),
    note: joined(/^\d+$/.test(spec.value.trim()) ? undefined : `Pinned to ${spec.value}`, source),
  };
}

export function memoryText(spec: InstanceResourceSpecification | undefined, fmt: ByteFormat): SpecificationText {
  if (!spec || spec.source === "unknown") return { value: NOT_REPORTED };
  if (spec.source === "unlimited" || !spec.value) return { value: "No limit" };
  return {
    // A percentage is a share of the host's memory, not a size.
    value: parseLxdSize(spec.value) === null ? `${spec.value} of host memory` : fmt.formatLxdSize(spec.value),
    note: SOURCE_NOTES[spec.source],
  };
}

export function rootDiskText(spec: InstanceRootDiskSpecification | undefined, fmt: ByteFormat): SpecificationText {
  if (!spec || spec.source === "unknown") return { value: NOT_REPORTED };
  return {
    value: spec.value ? fmt.formatLxdSize(spec.value) : "Pool default",
    note: joined(spec.pool ? `Pool ${spec.pool}` : undefined, SOURCE_NOTES[spec.source]),
  };
}

export function gpuText(effective: InstanceEffective | null | undefined): SpecificationText {
  const count = effective?.gpu_count;
  if (count === null || count === undefined) return { value: NOT_REPORTED };
  if (count === 0) return { value: "None" };
  return { value: plural(count, "GPU"), note: effective?.gpu_devices.join(", ") };
}

/** "Ubuntu 26.04 LTS", from what the image declared about itself. */
export function operatingSystem(config: VMInfo["config"]): string | null {
  const read = (key: string) => String(config?.[key] ?? "").trim();
  const os = read("image.os");
  if (!os) return read("image.description") || null;
  const release = read("image.version") || read("image.release");
  const name = os.charAt(0).toUpperCase() + os.slice(1);
  return [name, release].filter(Boolean).join(" ");
}

export function autostartText(value: InstanceEffective["autostart"] | undefined): SpecificationText {
  switch (value) {
    case "on":
      return { value: "On" };
    case "off":
      return { value: "Off" };
    case "unset":
      return { value: "Not set", note: "Returns to its last state after a host reboot" };
    default:
      return { value: NOT_REPORTED };
  }
}

export function flagText(value: boolean | null | undefined): string {
  return value === null || value === undefined ? NOT_REPORTED : value ? "On" : "Off";
}
