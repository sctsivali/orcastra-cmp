"use client";

import { DetailField, DetailGrid, DetailSection } from "@/components/detail/detail-field";
import { useByteFormat } from "@/hooks/use-byte-format";
import { NOT_REPORTED, cpuText, gpuText, memoryText, operatingSystem, rootDiskText } from "@/lib/instance-specification";
import type { VMInfo } from "@/types/api";
import { SpecificationValue } from "./specification-value";

export function SpecificationsSection({ instance }: { instance: VMInfo }) {
  const fmt = useByteFormat();
  const effective = instance.effective;
  return (
    <DetailSection title="Specifications">
      <DetailGrid cols={3}>
        <DetailField label="vCPU" value={<SpecificationValue {...cpuText(effective?.cpu)} />} />
        <DetailField label="Memory" value={<SpecificationValue {...memoryText(effective?.memory, fmt)} />} />
        <DetailField label="Root Disk" value={<SpecificationValue {...rootDiskText(effective?.root_disk, fmt)} />} />
        <DetailField label="GPU" value={<SpecificationValue {...gpuText(effective)} />} />
        <DetailField label="Operating System" value={<SpecificationValue value={operatingSystem(instance.config) ?? NOT_REPORTED} />} />
        {/* Raw: formatLabel would render x86_64 as "X86 64". */}
        <DetailField label="Architecture" value={instance.architecture || <SpecificationValue value={NOT_REPORTED} />} mono={!!instance.architecture} />
      </DetailGrid>
    </DetailSection>
  );
}
