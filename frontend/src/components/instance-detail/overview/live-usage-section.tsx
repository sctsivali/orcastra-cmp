"use client";

import { useState, type ReactNode } from "react";
import { DetailSection } from "@/components/detail/detail-field";
import { UsageMeter } from "@/components/ui/usage-meter";
import { useByteFormat } from "@/hooks/use-byte-format";
import { cpuReading, memoryReading } from "@/lib/instance-metrics-view";
import { NOT_REPORTED, rootDiskDevice } from "@/lib/instance-specification";
import { formatCount } from "@/lib/utils";
import type { InstanceMetrics, VMInfo } from "@/types/api";
import { describeMetricsError } from "../metrics/metrics-copy";

function Reading({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex justify-between gap-3 text-sm">
      <span className="text-muted-foreground">{label}</span>
      <span className="text-right tabular-nums">{children}</span>
    </div>
  );
}

const Missing = ({ children }: { children: ReactNode }) => <span className="text-muted-foreground">{children}</span>;

/** The Metrics tab's sample in one glance. Rendered only while the instance runs. */
export function LiveUsageSection({
  instance,
  metrics,
  error,
}: {
  instance: VMInfo;
  metrics?: InstanceMetrics;
  /** The last read's failure; an earlier sample stays on screen beside it. */
  error: unknown;
}) {
  const { formatBytes, formatByteQuota } = useByteFormat();
  // A retry clears the query's error, so the last one is kept until a read succeeds: without it
  // the text would switch between the failure and "Reading" on every attempt.
  const [lastError, setLastError] = useState<unknown>(null);
  if (error && error !== lastError) setLastError(error);
  if (!error && metrics && lastError) setLastError(null);
  if (instance.status !== "Running") return null;

  const failure = error ?? (metrics ? null : lastError);
  const problem = failure ? describeMetricsError(failure) : null;
  // A sample taken while the instance was stopped says nothing about now.
  const sample = metrics?.status === "Running" ? metrics : undefined;
  if (!sample) {
    return (
      <DetailSection title="Live Usage">
        <p className="text-sm text-muted-foreground">
          {problem ? `${problem.title}. ${problem.description}` : "Reading live usage…"}
        </p>
      </DetailSection>
    );
  }

  const missing =
    sample.guest_agent === "unreachable"
      ? "Needs the guest agent"
      : sample.guest_agent === "disabled"
        ? "Guest metrics are off"
        : NOT_REPORTED;
  const unavailable = new Set(sample.unavailable_sections);
  const cpu = cpuReading(sample);
  const memory = memoryReading(sample);
  const root = rootDiskDevice(instance)?.[0] ?? "root";
  const diskUsed = unavailable.has("disk") ? undefined : sample.disk_usage_bytes?.[root];
  const diskTotal = sample.disk_total_bytes?.[root];
  const quota = (used: number, total: number) => {
    const { value, unit } = formatByteQuota(used, total, 2);
    return unit ? `${value} ${unit}` : value;
  };

  return (
    <DetailSection title="Live Usage">
      {problem ? (
        <p className="text-xs text-muted-foreground" role="status">
          {problem.title}. Showing the last readings.
        </p>
      ) : null}
      <div className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-2">
        {cpu.state === "ready" ? (
          <UsageMeter
            label={cpu.unlimited ? "vCPU of the host" : "vCPU"}
            used={cpu.percent}
            total={100}
            value={`${cpu.percent.toFixed(1)}%`}
          />
        ) : (
          <Reading label="vCPU">
            <Missing>{cpu.state === "calculating" ? "Calculating…" : missing}</Missing>
          </Reading>
        )}
        {memory && memory.total > 0 && !memory.unlimited ? (
          <UsageMeter label="Memory" used={memory.used} total={memory.total} value={quota(memory.used, memory.total)} />
        ) : (
          <Reading label="Memory">{memory ? `${formatBytes(memory.used)} used` : <Missing>{missing}</Missing>}</Reading>
        )}
        {diskUsed !== undefined && diskTotal ? (
          <UsageMeter label="Root Disk" used={diskUsed} total={diskTotal} value={quota(diskUsed, diskTotal)} />
        ) : (
          <Reading label="Root Disk">
            {diskUsed !== undefined ? `${formatBytes(diskUsed)} used` : <Missing>{NOT_REPORTED}</Missing>}
          </Reading>
        )}
        <Reading label="Processes">
          {unavailable.has("processes") ? <Missing>{missing}</Missing> : formatCount(sample.processes)}
        </Reading>
      </div>
    </DetailSection>
  );
}
