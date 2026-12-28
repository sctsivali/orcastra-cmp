"use client";

import { Suspense, useRef } from "react";
import { Building2, KeyRound, ShieldCheck, UserCog } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AccessRequestsPanel } from "@/components/cluster-access/access-requests-panel";
import { LoadingLottiePage } from "@/components/loading-lottie";
import { PolicyManagementSection } from "@/components/policy-management-section";
import { ReadOnlyBanner } from "@/components/read-only-banner";
import { RefreshButton } from "@/components/ui/refresh-button";
import {
  SectionPanel, SectionSwitcher, useSectionChangeEffects, useVisitedSections, type SectionSwitcherItem,
} from "@/components/ui/section-switcher";
import { useClusterAccessToAnswer } from "@/hooks/use-cluster-access";
import { usePermissions } from "@/hooks/use-permissions";
import { useSettingsSection } from "@/hooks/use-settings-section";
import { api } from "@/lib/api";
import { OperatorsPanel } from "./operators-panel";
import { OrganizationsPanel } from "./organizations-panel";
import { useOperatorOrganizations, useOperators } from "./use-operators";

const SECTIONS = ["operators", "organizations", "policies", "requests"] as const;
type OperatorsSection = (typeof SECTIONS)[number];

/** Who signs in, where they work, what Tenants may do, and who asked for a cluster. */
function OperatorsContent() {
  const queryClient = useQueryClient();
  const { isAdmin } = usePermissions();
  const { section, select, hrefFor } = useSettingsSection(SECTIONS, "operators");
  const visited = useVisitedSections(section);
  const navRef = useRef<HTMLElement>(null);
  useSectionChangeEffects(section, navRef);

  // The same reads the sections make, shared, for the counts on the switcher.
  const operators = useOperators();
  const organizations = useOperatorOrganizations();
  const policies = useQuery({ queryKey: ["tenant-access-policies"], queryFn: () => api.tenantAccess.listPolicies() });
  const accessQuery = useClusterAccessToAnswer();

  const refreshAll = async () => {
    await Promise.all([
      operators.refreshNow(),
      organizations.refreshNow(),
      accessQuery.refetch({ throwOnError: true }),
      policies.refetch({ throwOnError: true }),
      queryClient.refetchQueries({ queryKey: ["user-groups"], type: "active" }),
    ]);
  };

  const access = accessQuery.data;
  const unanswered = access?.requests.filter((r) => r.state === "pending").length ?? 0;
  const items: SectionSwitcherItem<OperatorsSection>[] = [
    { id: "operators", label: "Operators", icon: UserCog, count: operators.data?.length },
    { id: "organizations", label: "Organizations", icon: Building2, count: organizations.data?.length },
    { id: "policies", label: "Access Policies", icon: ShieldCheck, count: policies.data?.policies?.length },
    {
      id: "requests",
      label: "Access Requests",
      icon: KeyRound,
      count: access ? access.requests.length + access.viewers.length : undefined,
      attention: { count: unanswered, label: unanswered === 1 ? "request needs an answer" : "requests need an answer" },
    },
  ];

  return (
    <div className="space-y-6 p-4 sm:p-8">
      <ReadOnlyBanner />
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold sm:text-3xl">Operators</h1>
          <p className="mt-1 text-sm text-muted-foreground sm:text-base">
            {isAdmin
              ? "Everyone who signs in, their organizations, and the clusters they may reach."
              : "Tenants of the organizations you run, and who may reach your clusters."}
          </p>
        </div>
        <RefreshButton label="Refresh operators" lastUpdatedAt={operators.dataUpdatedAt} onRefresh={refreshAll} />
      </div>

      <SectionSwitcher
        label="Operators sections"
        items={items}
        active={section}
        hrefFor={hrefFor}
        onSelect={select}
        navRef={navRef}
      />

      <SectionPanel id="operators" label="Operators" active={section === "operators"} visited={visited.has("operators")}>
        <OperatorsPanel />
      </SectionPanel>
      <SectionPanel id="organizations" label="Organizations" active={section === "organizations"} visited={visited.has("organizations")}>
        <OrganizationsPanel />
      </SectionPanel>
      <SectionPanel id="policies" label="Access Policies" active={section === "policies"} visited={visited.has("policies")}>
        <PolicyManagementSection />
      </SectionPanel>
      <SectionPanel id="requests" label="Access Requests" active={section === "requests"} visited={visited.has("requests")}>
        <AccessRequestsPanel />
      </SectionPanel>
    </div>
  );
}

// Suspense: the section and the table filters read useSearchParams.
export function OperatorsView(): JSX.Element {
  return (
    <Suspense fallback={<LoadingLottiePage />}>
      <OperatorsContent />
    </Suspense>
  );
}
