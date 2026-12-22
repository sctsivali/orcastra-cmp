"use client";

import { DetailField, DetailGrid, DetailSection } from "@/components/detail/detail-field";
import { usePermissions } from "@/hooks/use-permissions";
import { autostartText, flagText } from "@/lib/instance-specification";
import type { VMInfo } from "@/types/api";
import { SpecificationValue } from "./specification-value";

export function BootSecuritySection({ instance }: { instance: VMInfo }) {
  // How a container is confined on the host is not sent to a Tenant.
  const { isPartner } = usePermissions();
  const effective = instance.effective;
  const isVirtualMachine = instance.type === "virtual-machine";
  return (
    <DetailSection title="Boot and Security">
      <DetailGrid cols={3}>
        <DetailField label="Autostart" value={<SpecificationValue {...autostartText(effective?.autostart)} />} />
        {isVirtualMachine ? (
          <DetailField label="Secure Boot" value={<SpecificationValue value={flagText(effective?.secure_boot)} />} />
        ) : isPartner ? (
          <>
            <DetailField label="Nesting" value={<SpecificationValue value={flagText(effective?.nesting)} />} />
            <DetailField label="Privileged" value={<SpecificationValue value={flagText(effective?.privileged)} />} />
          </>
        ) : null}
      </DetailGrid>
    </DetailSection>
  );
}
