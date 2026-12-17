"use client";

import { useQuery } from "@tanstack/react-query";
import { useActorQueryScope } from "@/hooks/use-query-scope";
import { ACCOUNT_SIGN_INS_KEY, accountAPI } from "@/lib/account-api";
import { tasksAPI } from "@/lib/tasks-api";

/** How far back My activity reads: the cluster log keeps 30 days by default. */
export const ACTIVITY_DAYS = 30;
const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * The account's own sign-ins. Keyed by the signed-in actor, so another account's history never
 * shows after a switch. `enabled` lets the account menu read it only once it is opened.
 */
export function useAccountSignIns(limit: number, enabled = true) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: [...ACCOUNT_SIGN_INS_KEY, scopeKey, limit],
    queryFn: ({ signal }) => accountAPI.signIns(limit, signal),
    enabled: isAuthenticated && enabled,
    staleTime: 60_000,
  });
}

/** What this account did in the dashboard: its own audit lines in the cluster log. */
export function useMyActivity(limit: number) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: ["account-activity", scopeKey, limit],
    queryFn: ({ signal }) =>
      tasksAPI.log(
        {
          actor: "me",
          kind: ["audit"],
          since: new Date(Date.now() - ACTIVITY_DAYS * DAY_MS).toISOString(),
          limit,
        },
        { signal },
      ),
    enabled: isAuthenticated,
    staleTime: 30_000,
  });
}
