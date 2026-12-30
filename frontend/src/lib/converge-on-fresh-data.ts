import type { Query, QueryClient } from "@tanstack/react-query";
import { STALE_FOLLOW_UP_DELAYS_MS, wasServedStale } from "@/lib/api";

// Longer than the last follow-up delay, shorter than the slowest list's own poll.
const FOLLOW_UP_ROUND_MS = 60_000;
// React Query restarts a running read by default. A Refresh pressed just before the follow-up is
// already bringing the new rows; restarting it would ask every cluster twice.
const JOIN_RUNNING_READ = { cancelRefetch: false } as const;

/**
 * Ask again once the backend has replaced a stale answer (wasServedStale in lib/api.ts).
 *
 * At most STALE_FOLLOW_UP_DELAYS_MS.length looks per query while its answers stay stale, only
 * for a query something is still watching, and only while the page is visible: a hidden tab
 * catches up when it is shown again, since not every list polls.
 */
export function convergeOnFreshData(getClient: () => QueryClient | undefined) {
  const followUps = new Map<string, { attempt: number; at: number }>();
  const waitingForVisible = new Set<string>();
  const refetchWhenVisible = (client: QueryClient, queryHash: string) => {
    waitingForVisible.add(queryHash);
    if (waitingForVisible.size > 1) return;
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      const hashes = new Set(waitingForVisible);
      waitingForVisible.clear();
      document.removeEventListener("visibilitychange", onVisible);
      void client.refetchQueries(
        {
          type: "active",
          predicate: (query) => query.state.isInvalidated && hashes.has(query.queryHash),
        },
        JOIN_RUNNING_READ,
      );
    };
    document.addEventListener("visibilitychange", onVisible);
  };
  return (data: unknown, query: Query<unknown, unknown, unknown, readonly unknown[]>) => {
    if (!wasServedStale(data)) {
      followUps.delete(query.queryHash);
      return;
    }
    const last = followUps.get(query.queryHash);
    // A later visit gets its own looks; the ones used up belong to the visit before it.
    const attempt = last && Date.now() - last.at < FOLLOW_UP_ROUND_MS ? last.attempt : 0;
    const delay = STALE_FOLLOW_UP_DELAYS_MS[attempt];
    if (delay === undefined) return;
    followUps.set(query.queryHash, { attempt: attempt + 1, at: Date.now() });
    setTimeout(() => {
      const client = getClient();
      if (!client || client.getQueryCache().get(query.queryHash) !== query) return;
      const hidden = typeof document !== "undefined" && document.visibilityState !== "visible";
      // Marked out of date either way: a list warmed before anyone opened its page is read again
      // when the page mounts instead of passing its old rows off as just read.
      void client.invalidateQueries(
        {
          queryKey: query.queryKey,
          exact: true,
          refetchType: hidden ? "none" : "active",
        },
        JOIN_RUNNING_READ,
      );
      if (hidden) refetchWhenVisible(client, query.queryHash);
    }, delay);
  };
}
