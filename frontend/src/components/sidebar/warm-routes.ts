import type { QueryClient, QueryFunctionContext, QueryKey } from "@tanstack/react-query";

import { DEFAULT_TASK_WINDOW_MS, readTaskWindow, taskKeys } from "@/components/task-panel/hooks/use-tasks";
import { queryKeys, readStoragePools } from "@/hooks/use-lxd";
import { firstMigrationJobsPage, migrationQueryKeys } from "@/hooks/use-migrations";
import { api } from "@/lib/api";
import { readInstanceList } from "@/lib/instance-reconciliation";
import { KEEP_LIST_MS } from "@/lib/query-config";
import { readSnapshotList } from "@/lib/snapshot-reconciliation";

type Read = Pick<QueryFunctionContext, "signal">;

/** Fills the cache a route's page opens on. Settles when every read has, and rejects if one failed. */
export type RouteWarmer = () => Promise<unknown>;

const LIST_STALE_MS = 120_000;
const STATUS_STALE_MS = 30_000;

/** Menus whose endpoint has no response cache: read on hover, never for a page nobody asked for. */
export const LIVE_ROUTES: ReadonlySet<string> = new Set([
  "/inventory/server",
  "/inventory/identities",
  "/inventory/groups",
]);

/**
 * The reads each route's page starts with, for the sidebar's hover and idle warm-up.
 *
 * important: every key comes from the same factory and every read from the same call the page's
 * hook uses (hooks/use-lxd.ts). A literal key warms an entry no page reads. No read here asks for
 * fresh data.
 */
export function buildPrefetchMap(
  queryClient: QueryClient,
  actorScope: string,
  canViewNodeInventory: boolean,
): Record<string, RouteWarmer> {
  const warm = (queryKey: QueryKey, queryFn: (read: Read) => Promise<unknown>, staleTime: number) =>
    queryClient.fetchQuery({
      queryKey,
      queryFn,
      staleTime,
      // Rows of configuration may wait half an hour for their page. A status is dropped after the
      // client's default, so an old one is not what a page opens on.
      ...(staleTime === LIST_STALE_MS ? { gcTime: KEEP_LIST_MS } : {}),
      retry: false,
    });
  const all = (...reads: Promise<unknown>[]) => Promise.all(reads);

  // The same read useInstances makes, pending deletes included, so a hover cannot warm the
  // cache with a row that is being deleted.
  const instances = () =>
    warm(
      queryKeys.instancesFor(actorScope, undefined),
      ({ signal }) =>
        readInstanceList(queryClient, actorScope, () =>
          api.instances.list(undefined, undefined, undefined, undefined, undefined, { signal }),
        ),
      STATUS_STALE_MS,
    );
  const projects = () => warm(queryKeys.allProjectsFor(actorScope), (read) => api.projects.listAll(read), STATUS_STALE_MS);
  const clusters = () =>
    warm(queryKeys.clustersFor(actorScope, false), (read) => api.clusters.list(false, read), STATUS_STALE_MS);
  // The cluster inventory with its hardware is the operator's; a Tenant reads availability only.
  const nodes = () => {
    if (canViewNodeInventory) {
      return warm(queryKeys.nodesFor(actorScope), (read) => api.nodes.status(read), STATUS_STALE_MS);
    }
    return availability();
  };
  const availability = () =>
    warm(queryKeys.nodeAvailabilityFor(actorScope), (read) => api.nodes.availability(read), STATUS_STALE_MS);
  const warnings = () => {
    if (!canViewNodeInventory) return Promise.resolve();
    return all(
      warm(queryKeys.warningsFor(actorScope), (read) => api.warnings.list(undefined, read), STATUS_STALE_MS),
      warm(queryKeys.systemWarningsFor(actorScope), (read) => api.certificates.getSystemWarnings(read), STATUS_STALE_MS),
    );
  };

  return {
    "/": () => all(availability(), instances(), projects()),
    "/inventory": () => all(instances(), projects(), clusters(), nodes(), warnings()),
    "/inventory/instances": instances,
    "/inventory/monitoring": () =>
      all(
        warm(queryKeys.monitoringDashboardFor(actorScope), (read) => api.monitoring.getDashboard(read), STATUS_STALE_MS),
        warnings(),
      ),
    "/inventory/snapshots": () =>
      warm(
        queryKeys.fleetSnapshotsFor(),
        (read) => readSnapshotList(queryClient, actorScope, () => api.snapshots.listFleet(undefined, undefined, read)),
        LIST_STALE_MS,
      ),
    "/inventory/networks": () =>
      warm(queryKeys.networksFor(actorScope), (read) => api.networks.list(undefined, undefined, read), LIST_STALE_MS),
    "/inventory/network-acls": () =>
      warm(queryKeys.networkAclsFor(), (read) => api.networkACLs.list(undefined, undefined, read), LIST_STALE_MS),
    "/inventory/ipam": () => warm(queryKeys.ipamFor(actorScope), (read) => api.ipam.list(undefined, read), LIST_STALE_MS),
    "/inventory/storage-pools": () =>
      warm(
        queryKeys.storagePoolsFor(actorScope),
        (read) => readStoragePools(undefined, read, canViewNodeInventory),
        LIST_STALE_MS,
      ),
    "/inventory/storage-volumes": () => volumes(),
    "/inventory/iso-images": () => volumes(),
    "/inventory/images": () => warm(queryKeys.imagesFor(actorScope), (read) => api.images.listAll(read), LIST_STALE_MS),
    "/inventory/profiles": () =>
      warm(queryKeys.profilesFor(actorScope), (read) => api.profiles.list(undefined, undefined, read), LIST_STALE_MS),
    "/inventory/clusters": clusters,
    // The members themselves are read for the cluster chosen on the page.
    "/inventory/clustering/members": clusters,
    "/inventory/server": () =>
      warm(queryKeys.serverInfoFor(actorScope), (read) => api.server.list(undefined, read), LIST_STALE_MS),
    "/inventory/operations": () =>
      warm(
        taskKeys.window(actorScope, DEFAULT_TASK_WINDOW_MS),
        (read) => readTaskWindow(DEFAULT_TASK_WINDOW_MS, read),
        STATUS_STALE_MS,
      ),
    "/inventory/migrations": () =>
      queryClient.fetchInfiniteQuery({
        queryKey: migrationQueryKeys.jobList(actorScope, "active"),
        queryFn: ({ signal }) => firstMigrationJobsPage("active", signal),
        initialPageParam: 0,
        staleTime: STATUS_STALE_MS,
        retry: false,
      }),
    "/inventory/warnings": warnings,
    "/inventory/identities": () =>
      warm(queryKeys.identitiesFor(actorScope), (read) => api.identities.list(undefined, read), LIST_STALE_MS),
    "/inventory/groups": () =>
      warm(queryKeys.groupsFor(actorScope), (read) => api.groups.list(undefined, read), LIST_STALE_MS),
    "/regions": () => warm(queryKeys.regionsOverview, (read) => api.regions.getOverview(read), STATUS_STALE_MS),
    "/technologies": () =>
      canViewNodeInventory
        ? nodes()
        : warm(queryKeys.instanceSpecificationsFor(actorScope), (read) => api.instances.specifications(read), STATUS_STALE_MS),
  };

  // The volumes page and the ISO page read the same list.
  function volumes() {
    return warm(
      queryKeys.storageVolumesFor(actorScope),
      (read) => api.storageVolumes.list(undefined, undefined, read),
      LIST_STALE_MS,
    );
  }
}
