"use client";

import { DetailField, DetailGrid, DetailSection } from "@/components/detail/detail-field";
import { CopyableText } from "@/components/detail/copyable-text";
import { usePermissions } from "@/hooks/use-permissions";
import { NOT_REPORTED } from "@/lib/instance-specification";
import type { InstanceInterface, VMInfo } from "@/types/api";

function Addresses({
  family,
  reported,
  fixed,
  running,
}: {
  family: string;
  reported: string[] | null;
  fixed: string | null;
  running: boolean;
}) {
  // A reserved address belongs to the device, so it is known while the instance is stopped.
  const read = reported ?? [];
  const shown = fixed && !read.includes(fixed) ? [fixed, ...read] : read;
  if (shown.length === 0) {
    const absent = !running ? "Known while running" : reported ? "No address" : NOT_REPORTED;
    return <span className="text-muted-foreground">{absent}</span>;
  }
  return (
    <span className="flex flex-col gap-1">
      {shown.map((address) => (
        <span key={address} className="min-w-0">
          <CopyableText value={address} label={`${family} address ${address}`} />
          <span className="block text-xs text-muted-foreground">
            {address === fixed ? "Static" : family === "IPv4" ? "DHCP" : "Automatic"}
          </span>
        </span>
      ))}
    </span>
  );
}

function Interface({ nic, running, unnamed }: { nic: InstanceInterface; running: boolean; unnamed: string }) {
  return (
    <div className="space-y-2 rounded-md border p-3">
      <h4 className="break-all font-mono text-sm font-medium">{nic.name}</h4>
      <DetailGrid cols={2}>
        <DetailField label="IPv4" value={<Addresses family="IPv4" reported={nic.ipv4} fixed={nic.fixed_ipv4} running={running} />} />
        <DetailField label="IPv6" value={<Addresses family="IPv6" reported={nic.ipv6} fixed={nic.fixed_ipv6} running={running} />} />
        <DetailField label="Network" value={<span className="break-words">{nic.network ?? nic.parent ?? unnamed}</span>} />
        <DetailField label="MAC Address" value={nic.mac ?? NOT_REPORTED} mono={!!nic.mac} copyable={!!nic.mac} />
      </DetailGrid>
    </div>
  );
}

export function NetworkSection({ instance }: { instance: VMInfo }) {
  const { isPartner } = usePermissions();
  const interfaces = instance.effective?.interfaces;
  // A Tenant is not told the host's bridge, so for it an unnamed network is the provider's.
  const unnamed = isPartner ? NOT_REPORTED : "Provider network";
  return (
    <DetailSection title="Network">
      {!interfaces ? (
        <p className="text-sm text-muted-foreground">{NOT_REPORTED}</p>
      ) : interfaces.length === 0 ? (
        <p className="text-sm text-muted-foreground">No network interface</p>
      ) : (
        <div className="space-y-3">
          {interfaces.map((nic) => (
            <Interface key={nic.name} nic={nic} running={instance.status === "Running"} unnamed={unnamed} />
          ))}
        </div>
      )}
    </DetailSection>
  );
}
