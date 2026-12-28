"use client";

import { useCallback, useEffect, useMemo, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { usePermissions } from "@/hooks/use-permissions";
import { useActorQueryScope } from "@/hooks/use-query-scope";
import {
  clusterAccessAPI, VIEW_ONLY_REASON,
  type AccessLevel, type ClusterAccessToAnswer, type MyAccessRequest, type MyClusterAccess,
} from "@/lib/cluster-access";
import { reconcileMutationImpact } from "@/lib/mutation-coherence";

// Someone is watching for an answer while a request is open; otherwise the list only has to notice
// a new request, or a grant that ended, within a few minutes.
const OPEN_POLL_MS = 15_000;
const IDLE_POLL_MS = 3 * 60_000;
const OPEN = new Set(["pending", "delivering", "waiting", "failed"]);

/** The caller's own requests, and the clusters they may only look at. An Administrator has neither. */
export function useMyClusterAccess() {
  const { isPartner, isAdmin } = usePermissions();
  const { scopeKey } = useActorQueryScope();
  return useQuery({
    queryKey: ["cluster-access", "mine", scopeKey],
    queryFn: ({ signal }) => clusterAccessAPI.mine(signal),
    enabled: isPartner && !isAdmin,
    staleTime: 30_000,
    refetchInterval: (query) =>
      query.state.data?.requests.some((r) => OPEN.has(r.state)) ? OPEN_POLL_MS : IDLE_POLL_MS,
    refetchIntervalInBackground: false,
  });
}

/** Requests for the clusters the caller runs, and who may look at them. */
export function useClusterAccessToAnswer() {
  const { isPartner } = usePermissions();
  const { scopeKey } = useActorQueryScope();
  return useQuery({
    queryKey: ["cluster-access", "to-answer", scopeKey],
    queryFn: ({ signal }) => clusterAccessAPI.toAnswer(signal),
    enabled: isPartner,
    staleTime: 30_000,
    refetchInterval: (query) =>
      query.state.data?.requests.some((r) => r.state === "delivering" || r.state === "waiting")
        ? OPEN_POLL_MS
        : 60_000,
    refetchIntervalInBackground: false,
  });
}

export interface ViewOnlyClusters {
  /** Why nothing on this cluster can be changed, or undefined when View Only does not apply. */
  viewOnlyReason: (clusterId: string | null | undefined) => string | undefined;
}

/**
 * The clusters this Partner was given View Only on.
 *
 * Display only: the server refuses every change on them whatever this answers, so an unread or
 * failed list leaves the controls as they are.
 */
export function useViewOnlyClusters(): ViewOnlyClusters {
  const { data } = useMyClusterAccess();
  const listed = data?.view_only_clusters;
  const clusters = useMemo(() => new Set(listed ?? []), [listed]);
  const viewOnlyReason = useCallback(
    (clusterId: string | null | undefined) =>
      clusterId && clusters.has(clusterId) ? VIEW_ONLY_REASON : undefined,
    [clusters],
  );
  return { viewOnlyReason };
}

const reachOf = (data: MyClusterAccess): string =>
  [
    ...data.view_only_clusters.map((id) => `view:${id}`),
    ...data.requests.filter((r) => r.state === "approved").map((r) => `${r.level}:${r.cluster_id}`),
  ].sort().join("|");

/**
 * Read every list again when an answer changes which clusters the caller reaches. The approval is
 * someone else's write, so nothing in this browser would otherwise know that a cluster arrived.
 */
export function useClusterArrival(data: MyClusterAccess | undefined): void {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  const seen = useRef<{ scope: string; reach: string } | null>(null);
  const reach = data ? reachOf(data) : null;
  useEffect(() => {
    if (reach === null) return;
    const before = seen.current;
    seen.current = { scope: scopeKey, reach };
    if (before && before.scope === scopeKey && before.reach !== reach) {
      void reconcileMutationImpact(queryClient, "cluster.register").catch(() => undefined);
    }
  }, [queryClient, reach, scopeKey]);
}

/** The list keeps one request for a cluster, the newest (services/cluster_access/listing.py). */
const isReplacedBy = (before: MyAccessRequest, sent: MyAccessRequest): boolean =>
  before.cluster_id === sent.cluster_id && before.asked_as === sent.asked_as;

export function useAskForAccess() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  return useMutation({
    mutationFn: clusterAccessAPI.ask,
    // Shown from the answer itself, so a list that cannot be read next does not hide a request sent.
    onSuccess: (sent) =>
      queryClient.setQueryData<MyClusterAccess>(["cluster-access", "mine", scopeKey], (before) => ({
        view_only_clusters: before?.view_only_clusters ?? [],
        requests: [sent, ...(before?.requests ?? []).filter((r) => r.id !== sent.id && !isReplacedBy(r, sent))],
      })),
    onSettled: () => reconcileMutationImpact(queryClient, "cluster-access.ask").catch(() => undefined),
  });
}

/**
 * Each answer returns the list as it now stands, shown at once. The lists are read again after a
 * refusal too, because the usual cause is that someone else answered first.
 */
function useShowAnswer() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  return (data: ClusterAccessToAnswer) =>
    queryClient.setQueryData(["cluster-access", "to-answer", scopeKey], data);
}

export function useApproveAccess() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...answer }: { id: string; level: AccessLevel; organization_id?: number }) =>
      clusterAccessAPI.approve(id, answer),
    onSuccess: useShowAnswer(),
    onSettled: () => reconcileMutationImpact(queryClient, "cluster-access.answer").catch(() => undefined),
  });
}

export function useDeclineAccess() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => clusterAccessAPI.decline(id),
    onSuccess: useShowAnswer(),
    onSettled: () => reconcileMutationImpact(queryClient, "cluster-access.answer").catch(() => undefined),
  });
}

export function useRetryAccess() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => clusterAccessAPI.retry(id),
    onSuccess: useShowAnswer(),
    onSettled: () => reconcileMutationImpact(queryClient, "cluster-access.answer").catch(() => undefined),
  });
}

export function useRemoveViewer() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (viewerId: number) => clusterAccessAPI.removeViewer(viewerId),
    onSettled: () => reconcileMutationImpact(queryClient, "cluster-access.answer").catch(() => undefined),
  });
}
