"use client";

import type { QueryClient } from "@tanstack/react-query";
import { useActorQueryScope } from "@/hooks/use-query-scope";
import { useRefreshableQuery } from "@/hooks/use-refreshable-query";
import { reconcileMutationImpact } from "@/lib/mutation-coherence";
import { miniApi } from "../api";

export function useOperators() {
  const { scopeKey } = useActorQueryScope();
  return useRefreshableQuery({ queryKey: ["mini-operators", scopeKey], queryFn: () => miniApi.listOperators() });
}

/** Kept under the shared `organizations` key, so an approval or a binding reads it again too. */
export function useOperatorOrganizations({ enabled = true }: { enabled?: boolean } = {}) {
  const { scopeKey } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: ["organizations", "operators", scopeKey],
    queryFn: () => miniApi.listOrganizations(),
    enabled,
  });
}

/**
 * What a change to an operator or a member shows up in besides the organizations: the operators,
 * the keys that are ending, and the requests and View Only that ended with the role.
 */
export const OPERATOR_KEYS = [["mini-operators"], ["user-groups"], ["cluster-access"]];

export async function refreshOperators(queryClient: QueryClient): Promise<void> {
  await reconcileMutationImpact(queryClient, "organization.write", {
    queryKeys: OPERATOR_KEYS,
  }).catch(() => undefined);
}
