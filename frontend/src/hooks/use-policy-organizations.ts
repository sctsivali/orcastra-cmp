"use client";

import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, integrationsAPI } from "@/lib/api";
import { editionShows } from "@/lib/edition";
import type { IntegrationOrganization } from "@/types";

/** What the policy screens need of an organization: whose policy it is. */
export type PolicyOrganization = Pick<IntegrationOrganization, "id" | "name">;

const SYNCED = editionShows("integrations.synced-organizations");
const NONE: PolicyOrganization[] = [];

/**
 * The organizations the caller may write access policies for: the synced ones they belong to. An
 * edition without synced organizations has only its own, and no endpoint that lists the others.
 */
export function usePolicyOrganizations({ enabled = true }: { enabled?: boolean } = {}): PolicyOrganization[] {
  const { data: synced } = useQuery({
    queryKey: ["integration-organizations"],
    queryFn: () => integrationsAPI.listOrganizations(),
    enabled: enabled && SYNCED,
  });
  // The backend filters by membership.
  const { data: mine } = useQuery({
    queryKey: ["organizations"],
    queryFn: () => api.organizations.list(),
    enabled,
  });
  return useMemo(() => {
    if (!mine) return NONE;
    if (!SYNCED) return mine.filter((org) => org.is_active);
    const ids = new Set(mine.map((org) => Number(org.id)));
    return (synced ?? []).filter((org) => ids.has(org.id));
  }, [mine, synced]);
}
