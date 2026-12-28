/** React Query hooks for the LXD resources the dashboard reads and changes. */

import {
  useQuery,
  useMutation,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useRefreshableQuery } from "@/hooks/use-refreshable-query";
import { useActorQueryScope } from "@/hooks/use-query-scope";
import {
  isMetricsAccessError,
  metricsRefetchInterval,
  shouldRetryMetrics,
} from "@/lib/instance-metrics-polling";
import { DEFAULT_HISTORY_WINDOW_SECONDS, HISTORY_WINDOWS } from "@/lib/monitoring-history";
import { usePermissions } from "@/hooks/use-permissions";
import { useEffect, useRef, useState } from "react";
import {
  APIError,
  type CertificateLifetime,
  type CertificateRenewalRequest,
  type ClusterRegisterRequest,
  type MetricsHistoryPoint,
} from "@/types/api";
import { 
  vmAPI, 
  imageAPI, 
  nodeAPI, 
  projectAPI, 
  tagAPI, 
  healthCheck,
  api,
  fetchAPI,
  isAuthActorSynchronized,
  carryStaleMark,
  type ReadOptions,
} from "@/lib/api";
import { keyFor, removePendingCreate } from "@/lib/pending-creates";
import {
  clearSnapshotDelete,
  markSnapshotDeleted,
  readSnapshotList,
  refreshSnapshotSlice,
  settleSnapshotDelete,
  type SnapshotIdentity,
} from "@/lib/snapshot-reconciliation";
import { toast } from "@/hooks/use-toast";
import {
  VMCreateRequest,
  InstanceCreateRequest,
  InstanceSpecificationPreflightRequest,
  InstanceSpecificationUpdateRequest,
  VMActionRequest,
  ProjectCreateRequest,
  SnapshotCreateRequest,
  SnapshotRestoreRequest,
  ProfileCreateRequest,
  ProfileUpdateRequest,
} from "@/types";
import {
  ATTENDED_DATA_CONFIG,
  DYNAMIC_DATA_CONFIG,
  ON_DEMAND_CONFIG,
  POLL_MS,
  SEMI_STATIC_DATA_CONFIG,
  STATIC_DATA_CONFIG,
  backingOffInterval,
  jitter,
} from "@/lib/query-config";
import {
  reconcileMutationImpact,
  type MutationImpactId,
} from "@/lib/mutation-coherence";
import {
  optimisticallyRemoveExactInstance,
  readInstanceList,
  reconcileInstanceFleet,
  restoreExactInstanceRollback,
  settleInstanceDelete,
  type InstanceDeleteRollback,
  type InstanceIdentity,
} from "@/lib/instance-reconciliation";

export const queryKeys = {
  vms: ["vms"] as const,
  vmsFor: (actorScope: string, host?: string, status?: string) =>
    ["vms", actorScope, { host, status }] as const,
  instances: ["instances"] as const,
  instancesFor: (actorScope: string, host?: string, project?: string) =>
    ["instances", actorScope, host ?? "*", project ?? "*"] as const,
  vm: (
    actorScope: string,
    name: string,
    host: string,
    project?: string,
  ) => ["vm", actorScope, host, project ?? "default", name] as const,
  instanceMetrics: (
    actorScope: string,
    host: string,
    instanceName: string,
    project: string,
  ) => ["instanceMetrics", actorScope, host, project, instanceName] as const,
  instanceDetail: (
    actorScope: string,
    host: string,
    project: string,
    name: string,
  ) => ["instance", actorScope, host, project, name] as const,
  instanceSpecification: (
    actorScope: string,
    host: string,
    project: string,
    name: string,
    nonce: number,
  ) => ["instanceSpecification", actorScope, host, project, name, nonce] as const,
  instanceOperation: (actorScope: string, jobId: string) =>
    ["instanceOperation", actorScope, jobId] as const,
  instanceWritePolicy: (actorScope: string, host: string) =>
    ["instanceWritePolicy", actorScope, host] as const,
  instanceSnapshots: (
    actorScope: string,
    host: string,
    project: string,
    instanceName: string,
  ) => ["instanceSnapshots", actorScope, host, project, instanceName] as const,
  snapshotSchedules: (
    actorScope: string,
    host?: string,
    project?: string,
    instanceName?: string,
  ) => [
    "snapshotSchedules",
    actorScope,
    host ?? "*",
    project ?? "*",
    instanceName ?? "*",
  ] as const,
  memberResources: (actorScope: string, node: string, memberName: string) =>
    ["memberResources", actorScope, node, memberName] as const,
  images: ["images"] as const,
  imagesByHost: (actorScope: string, host: string) =>
    ["images", actorScope, host] as const,
  // The list keys below are shared by their hooks and by the sidebar's hover warm-up
  // (components/sidebar/nav-config.tsx), so the warm-up fills the entries the pages read.
  imagesFor: (actorScope: string) => [...queryKeys.images, actorScope] as const,
  networksFor: (actorScope: string, host?: string, project?: string, requestEpoch?: number) =>
    ["networks", actorScope, host, project ?? null, requestEpoch ?? 0] as const,
  storagePoolsFor: (actorScope: string, host?: string, requestEpoch?: number) =>
    ["storagePools", actorScope, host, requestEpoch ?? 0] as const,
  storageVolumesFor: (actorScope: string, pool?: string, host?: string, requestEpoch?: number) =>
    ["storageVolumes", actorScope, pool, host, requestEpoch ?? 0] as const,
  profilesFor: (actorScope: string, host?: string, project?: string) =>
    ["profiles", actorScope, host, project ?? null] as const,
  ipamFor: (actorScope: string, host?: string) => ["ipam", actorScope, host] as const,
  networkAclsFor: (host?: string, project?: string) =>
    ["networkACLs", host, project ?? null] as const,
  // A store read is keyed apart from the host's fleet slice, which useImages(host) owns with a
  // different shape (an array of one response).
  imageStore: (actorScope: string, host: string, project: string) =>
    ["images", actorScope, host, "store", project] as const,
  // Every store on a host, distinct from useImages(host)'s one-element array under
  // ["images", actorScope, host].
  imageStores: (actorScope: string, host: string) =>
    ["images", actorScope, host, "stores"] as const,
  nodes: ["nodes"] as const,
  nodesFor: (actorScope: string) => ["nodes", actorScope] as const,
  nodeNames: ["nodeNames"] as const,
  nodeNamesFor: (actorScope: string) => ["nodeNames", actorScope] as const,
  nodeAvailability: ["nodeAvailability"] as const,
  nodeAvailabilityFor: (actorScope: string) => ["nodeAvailability", actorScope] as const,
  nodeResources: (actorScope: string, nodeName: string) =>
    ["nodeResources", actorScope, nodeName] as const,
  nodeGpus: (actorScope: string, nodeName: string) =>
    ["nodeGpus", actorScope, nodeName] as const,
  projects: (host: string) => ["projects", host] as const,
  projectsFor: (actorScope: string, host: string) =>
    ["projects", host, actorScope] as const,
  allProjects: ["projects", "all"] as const,
  allProjectsFor: (actorScope: string) => ["projects", "all", actorScope] as const,
  clusters: ["clusters"] as const,
  clustersFor: (actorScope: string, fresh: boolean) =>
    ["clusters", actorScope, { fresh }] as const,
  health: ["health"] as const,
  warningsFor: (actorScope: string, host?: string) => ["warnings", actorScope, host] as const,
  systemWarningsFor: (actorScope: string) => ["systemWarnings", actorScope] as const,
  serverInfoFor: (actorScope: string, host?: string) => ["serverInfo", actorScope, host] as const,
  identitiesFor: (actorScope: string, host?: string) => ["identities", actorScope, host] as const,
  groupsFor: (actorScope: string, host?: string) => ["groups", actorScope, host] as const,
  fleetSnapshotsFor: (host?: string, project?: string) =>
    ["fleetSnapshots", host ?? null, project ?? null] as const,
  monitoringDashboardFor: (actorScope: string) => ["monitoring", "dashboard", actorScope] as const,
  instanceSpecificationsFor: (actorScope: string) => ["instanceSpecifications", actorScope] as const,
  myKeys: ["my-keys"] as const,
  regionsOverview: ["regions", "overview"] as const,
};

function useMonitoringScopeKey() {
  return useActorQueryScope().scopeKey;
}

function normalizeProject(project?: string | null) {
  return project || "default";
}

function refreshInstanceQueries(queryClient: QueryClient) {
  void reconcileMutationImpact(queryClient, "instance.state");
}

function reconcile(
  queryClient: QueryClient,
  impact: MutationImpactId,
  queryKeys?: readonly (readonly unknown[])[],
) {
  return reconcileMutationImpact(queryClient, impact, { queryKeys });
}

// What the same-origin proxy answers when the backend did not (app/api/v1/[[...path]]/route.ts).
const PROXY_GAVE_UP = "Backend unavailable";

/**
 * A write whose answer never arrived: the browser or the proxy route gave up (504, 502), or the
 * backend answered 504 because the cluster had not finished. The change may still land, so the
 * caller says it is still running instead of reporting a failure.
 */
export function isWriteOutcomeUnknown(error: unknown): boolean {
  if (!(error instanceof APIError)) return false;
  // A 502 from the backend itself carries the cluster's refusal, which is an answer.
  return error.status === 504 || (error.status === 502 && error.message === PROXY_GAVE_UP);
}

// Past the backend's longest write wall (profile writes, 240 s), so the last read sees the end.
const UNKNOWN_WRITE_REREADS_MS = [0, 30_000, 120_000, 300_000] as const;

/**
 * Re-read what a write of unknown outcome touches until the backend can no longer be working on
 * it, so the lists catch up on their own whichever way it ended. Stops if the account changes.
 */
function followUnknownWrite(queryClient: QueryClient, actorScope: string, impact: MutationImpactId) {
  for (const delay of UNKNOWN_WRITE_REREADS_MS) {
    setTimeout(() => {
      if (!isAuthActorSynchronized(actorScope)) return;
      void reconcile(queryClient, impact).catch(() => undefined);
    }, delay);
  }
}

function removeInstanceDetails(
  queryClient: QueryClient,
  actorScope: string,
  name: string,
  host: string,
  project?: string | null,
) {
  const effectiveProject = normalizeProject(project);
  queryClient.removeQueries({
    queryKey: queryKeys.instanceDetail(actorScope, host, effectiveProject, name),
    exact: true,
  });
  queryClient.removeQueries({
    queryKey: queryKeys.vm(actorScope, name, host, effectiveProject),
    exact: true,
  });
}

const defaultRetryConfig = {
  retry: 3,
  retryDelay: (attemptIndex: number) => Math.min(1000 * 2 ** attemptIndex, 30000),
};

// VMs Hooks
export function useVMs(host?: string, status?: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const [fleetInterval] = useState(() => jitter(POLL_MS.fleet));
  return useQuery({
    queryKey: queryKeys.vmsFor(scopeKey, host, status),
    queryFn: ({ signal }) => vmAPI.list(host, status, undefined, undefined, { signal }),
    enabled: isAuthenticated,
    // Matched to the 180s backend response cache: capacity and state move without
    // anyone acting in this console, so a manual refresh alone is not enough.
    refetchInterval: fleetInterval,
    refetchIntervalInBackground: false,
    ...STATIC_DATA_CONFIG,
  });
}

export function useVM(name: string, host: string, project = "default") {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: queryKeys.vm(scopeKey, name, host, project),
    queryFn: () => vmAPI.get(name, host, project),
    enabled: isAuthenticated && !!name && !!host,
  });
}

export function useCreateVM() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: (data: VMCreateRequest) => vmAPI.create(data),
    onSuccess: () => reconcile(queryClient, "instance.create-legacy"),
  });
}

export function useStartVM() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({
      name,
      request,
    }: {
      name: string;
      request: VMActionRequest;
    }) => vmAPI.start(name, request),
    onSuccess: () => {
      refreshInstanceQueries(queryClient);
    },
  });
}

export function useStopVM() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({
      name,
      request,
    }: {
      name: string;
      request: VMActionRequest;
    }) => vmAPI.stop(name, request),
    onSuccess: () => {
      refreshInstanceQueries(queryClient);
    },
  });
}

export function useRestartVM() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({
      name,
      request,
    }: {
      name: string;
      request: VMActionRequest;
    }) => vmAPI.restart(name, request),
    onSuccess: () => {
      refreshInstanceQueries(queryClient);
    },
  });
}

// Instance Metrics Hook
export function useInstanceMetrics(
  host: string,
  instanceName: string,
  project = "default",
  enabled = true
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();

  return useQuery({
    queryKey: queryKeys.instanceMetrics(scopeKey, host, instanceName, project),
    queryFn: () => vmAPI.getMetrics(host, instanceName, project),
    enabled: (query) =>
      isAuthenticated && enabled && !!host && !!instanceName &&
      !isMetricsAccessError(query.state.error),
    // Five seconds is fast enough to read as live without opening a WebSocket per dialog. The
    // cadence rules (refusal, Retry-After, backoff, stopped, second sample) live in
    // lib/instance-metrics-polling.ts.
    refetchInterval: metricsRefetchInterval,
    refetchIntervalInBackground: false,
    staleTime: POLL_MS.live / 2,
    retry: shouldRetryMetrics,
    retryOnMount: false,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
  });
}

// Images Hooks
export function useImages(host?: string, opts?: { enabled?: boolean }) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const [fleetInterval] = useState(() => jitter(POLL_MS.fleet));
  return useRefreshableQuery({
    queryKey: host
      ? queryKeys.imagesByHost(scopeKey, host)
      : queryKeys.imagesFor(scopeKey),
    enabled: isAuthenticated && (opts?.enabled ?? true),
    queryFn: async (read) => {
      if (host) {
        const result = await imageAPI.listByHost(host, undefined, read);
        return [result]; // Same array shape as listAll
      }
      return imageAPI.listAll(read);
    },
    // Matched to the 180s backend response cache: capacity and state move without
    // anyone acting in this console, so a manual refresh alone is not enough.
    refetchInterval: fleetInterval,
    refetchIntervalInBackground: false,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

// The image store a project reads on a host. The backend resolves `features.images`, so the
// response's `project` is the store that answered (its own, or `default` when the
// project shares the host's store).
export function useImagesByHost(
  host: string,
  project = "default",
  opts?: { enabled?: boolean; requestEpoch?: number },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: [
      ...queryKeys.imageStore(scopeKey, host, project),
      opts?.requestEpoch ?? 0,
    ],
    queryFn: ({ signal }) => imageAPI.listByHost(host, project, { signal }),
    enabled: isAuthenticated && !!host && (opts?.enabled ?? true),
    staleTime: 60000,
  });
}

// Every image store on a host the caller may see; rows carry their store. Keyed under
// ["images", actorScope, host] so the invalidations that reach the fleet list reach this too.
export function useImageStores(host?: string, opts?: { enabled?: boolean }) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: queryKeys.imageStores(scopeKey, host ?? ""),
    queryFn: () => imageAPI.listStores(host ?? ""),
    enabled: isAuthenticated && !!host && (opts?.enabled ?? true),
    staleTime: 60000,
  });
}

export function useDeleteImage() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      fingerprint,
      host,
      force,
      project,
    }: {
      fingerprint: string;
      host: string;
      force?: boolean;
      project?: string;
    }) => imageAPI.delete(fingerprint, host, force, project),
    onSuccess: () => reconcile(queryClient, "image.delete"),
  });
}

/** The remote catalogue, narrowed to what `engine` can pull (Incus reads its own server). */
export function useRemoteImages(opts?: { enabled?: boolean; engine?: string | null }) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const engine = opts?.engine ? opts.engine.toLowerCase() : null;
  return useRefreshableQuery({
    queryKey: ["remoteImages", scopeKey, engine ?? "all"],
    queryFn: (read) => imageAPI.listRemote(read, engine),
    enabled: isAuthenticated && (opts?.enabled ?? true),
    // Remote catalog changes ~daily and the backend caches it for 1h.
    staleTime: 1000 * 60 * 30,
    gcTime: 1000 * 60 * 60,
    refetchOnWindowFocus: false,
  });
}

// Nodes Hooks
export function useNodesStatus() {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  // Lazy initialiser, so the cadence is fixed per hook instance instead of changing on every
  // render. Jitter keeps a page of cards from refetching in one burst when the TTL expires.
  const [fleetInterval] = useState(() => jitter(POLL_MS.fleet));
  return useRefreshableQuery({
    queryKey: queryKeys.nodesFor(scopeKey),
    queryFn: (read) => nodeAPI.status(read),
    enabled: isAuthenticated,
    // Matched to the 180s backend cache: polling faster returns the identical cached body.
    refetchInterval: fleetInterval,
    refetchIntervalInBackground: false,
    staleTime: POLL_MS.fleet / 2,
    retry: 3,
    refetchOnWindowFocus: false,
    // Not "always": the sidebar prefetches this key on hover, and "always" would fire a full
    // fan-out per hover. Registration freshness comes from the invalidations.
    refetchOnMount: true,
  });
}

export function useNodeNames() {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: queryKeys.nodeNamesFor(scopeKey),
    queryFn: ({ signal }) => nodeAPI.names({ signal }),
    enabled: isAuthenticated,
    // Membership changes when a cluster is registered or removed. Those writes invalidate this
    // key while no picker is mounted, so the next picker to mount refetches it (refetchOnMount,
    // the QueryClient default); the three minutes bound everything else.
    staleTime: 1000 * 60 * 3,
    gcTime: 1000 * 60 * 60 * 24,
    refetchOnWindowFocus: false,
    // Catalog data does not poll; a first-load failure recovers through the retry here, the
    // remount retry, and the Retry the picker offers. Never a 429: that would be a storm.
    retry: STATIC_DATA_CONFIG.retry,
  });
}

/**
 * Per-cluster reachability for node pickers.
 *
 * Keyed apart from nodeNames: this polls every minute, and a shared key would drag the name
 * list along with it. The backend answers from the cached /nodes fan-out.
 */
export function useNodeAvailability() {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.nodeAvailabilityFor(scopeKey),
    queryFn: (read) => nodeAPI.availability(read),
    enabled: isAuthenticated,
    // The attended tier, whose 60s cadence is matched to the 45s backend TTL.
    ...ATTENDED_DATA_CONFIG,
  });
}

export function useUpdateNodeDisplayName() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({ nodeName, displayName }: { nodeName: string; displayName: string }) =>
      nodeAPI.updateDisplayName(nodeName, displayName),
    onSuccess: () => reconcile(queryClient, "node.update"),
  });
}

export function useInvalidateNodeCache() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: (nodeName: string) => nodeAPI.invalidateCache(nodeName),
    onSuccess: () => reconcile(queryClient, "node.cache"),
  });
}

export function useInvalidateAllNodesCache() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: () => nodeAPI.invalidateAllCache(),
    onSuccess: () => reconcile(queryClient, "node.cache"),
  });
}

/**
 * Live resources for one cluster, for a surface someone is looking at right now.
 *
 * important: GET /nodes/{node}/resources is uncached on the backend, so every poll is a real
 * call into that one cluster. Gate it on the panel being open; the poll backs off geometrically
 * once it starts failing. The key is per actor and node, so the back-off holds for one cluster
 * (/nodes is one fan-out and cannot back off for a single member).
 */
export function useNodeResources(nodeName: string, opts?: { enabled?: boolean }) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: queryKeys.nodeResources(scopeKey, nodeName),
    queryFn: () => nodeAPI.resources(nodeName),
    ...DYNAMIC_DATA_CONFIG,
    enabled: isAuthenticated && (opts?.enabled ?? true) && !!nodeName,
    refetchInterval: backingOffInterval(POLL_MS.active),
    refetchIntervalInBackground: false,
  });
}

export function useNodeGpus(
  nodeName: string,
  opts?: { enabled?: boolean; requestEpoch?: number },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: [...queryKeys.nodeGpus(scopeKey, nodeName), opts?.requestEpoch ?? 0],
    queryFn: ({ signal }) => nodeAPI.gpus(nodeName, { signal }),
    enabled: isAuthenticated && !!nodeName && (opts?.enabled ?? true),
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

// Projects Hooks
export function useAllProjects(options: { enabled?: boolean } = {}) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.allProjectsFor(scopeKey),
    // `opts` carries {fresh} through to fetchRead, which appends the cache-bypass parameter.
    // Without it a Retry in the API-key project picker re-reads the same 30s server cache and
    // reports success on the same unreachable cluster.
    queryFn: (opts) => projectAPI.listAll(opts),
    enabled: isAuthenticated && (options.enabled ?? true),
    refetchInterval: 300000,
    staleTime: 30000,
    retry: (failureCount: number, error: unknown) => {
      // No retry on auth or rate-limit errors. Match on the status: the 429 message is human
      // text and does not carry the code.
      if (error instanceof APIError && [401, 403, 429].includes(error.status)) return false;
      return failureCount < 2;
    },
    retryDelay: (attemptIndex: number) => Math.min(1000 * 2 ** attemptIndex, 10000),
    refetchOnWindowFocus: false,
  });
}

export function useProjects(
  host: string,
  options: { enabled?: boolean; verifyFresh?: boolean; requestEpoch?: number } = {},
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: [...queryKeys.projectsFor(scopeKey, host), options.requestEpoch ?? 0],
    queryFn: ({ signal }) => projectAPI.list(host, { signal }),
    enabled: isAuthenticated && !!host && (options.enabled ?? true),
    staleTime: options.verifyFresh ? 0 : 30000,
    refetchOnMount: options.verifyFresh ? "always" : true,
  });
}

/**
 * How much of a project's limits is allocated, for the create form's quota line. Read only
 * once a node and a project are chosen and the project sets a limit; a create or delete
 * invalidates it server-side and through refreshInstanceQueries.
 */
export function useProjectUsage(
  host: string,
  project: string,
  opts?: { enabled?: boolean; requestEpoch?: number },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: ["projectUsage", scopeKey, host, project, opts?.requestEpoch ?? 0],
    queryFn: ({ signal }) => projectAPI.usage(host, project, { signal }),
    enabled: isAuthenticated && (opts?.enabled ?? true) && !!host && !!project,
    staleTime: 30000,
    retry: (failureCount: number, error: unknown) =>
      !(error instanceof APIError && [401, 403, 404, 429].includes(error.status)) && failureCount < 1,
    refetchOnWindowFocus: false,
  });
}

export function useCreateProject() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: (data: ProjectCreateRequest) => projectAPI.create(data),
    onSuccess: () => reconcile(queryClient, "project.write"),
  });
}

/**
 * A project delete the cluster may still finish: the backend says so with 503
 * `project_write_unknown`, and a 502 or 504 means no answer arrived at all.
 */
export function isProjectDeleteUnknown(error: unknown): boolean {
  if (!(error instanceof APIError)) return false;
  if (error.status === 502 || error.status === 504) return true;
  const detail = error.detail;
  return (
    typeof detail === "object" &&
    detail !== null &&
    (detail as { code?: unknown }).code === "project_write_unknown"
  );
}

const UNKNOWN_PROJECT_DELETE_FOLLOW_MS = 2 * 60_000;
const UNKNOWN_PROJECT_DELETE_POLL_MS = 10_000;

/**
 * Read the cluster's projects every ten seconds, for up to two minutes, until the one being
 * deleted is gone, then reconcile once more. The reads are unforced: the backend clears its project
 * caches when the delete settles, so they cost no forced-refresh budget.
 */
async function followUnknownProjectDelete(
  queryClient: QueryClient,
  actorScope: string,
  host: string,
  projectName: string,
): Promise<void> {
  const deadline = Date.now() + UNKNOWN_PROJECT_DELETE_FOLLOW_MS;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, UNKNOWN_PROJECT_DELETE_POLL_MS));
    if (!isAuthActorSynchronized(actorScope)) return;
    try {
      const listing = await projectAPI.list(host);
      if (listing.reachable === false) continue;
      if (!listing.projects.some((project) => project.name === projectName)) break;
    } catch {
      continue;
    }
  }
  if (isAuthActorSynchronized(actorScope)) await reconcile(queryClient, "project.write");
}

export function useDeleteProject() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();

  return useMutation({
    mutationFn: ({ host, projectName }: { host: string; projectName: string }) =>
      projectAPI.delete(host, projectName),
    onSuccess: () => reconcile(queryClient, "project.write"),
    onError: (error, { host, projectName }) => {
      if (!isProjectDeleteUnknown(error)) return;
      void reconcile(queryClient, "project.write");
      void followUnknownProjectDelete(queryClient, scopeKey, host, projectName).catch(() => undefined);
    },
  });
}

export function useUpdateProject() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({ host, projectName, data }: { host: string; projectName: string; data: any }) => 
      projectAPI.update(host, projectName, data),
    onSuccess: () => reconcile(queryClient, "project.write"),
  });
}

// Tags Hooks
export function useUpdateInstanceTags() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({ host, instanceName, tags, project }: { 
      host: string; 
      instanceName: string; 
      tags: string[]; 
      project?: string 
    }) => tagAPI.updateInstanceTags(host, instanceName, tags, project),
    onSuccess: (_, variables) => reconcile(queryClient, "instance.tags", [
      tagQueryKeys.resourceTags(
        "instance",
        variables.instanceName,
        variables.host,
        variables.project,
      ),
    ]),
  });
}

export function useUpdateProjectTags() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({ host, projectName, tags }: { 
      host: string; 
      projectName: string; 
      tags: string[] 
    }) => tagAPI.updateProjectTags(host, projectName, tags),
    onSuccess: (_, variables) => reconcile(queryClient, "project.write", [
      tagQueryKeys.resourceTags("project", variables.projectName, variables.host),
    ]),
  });
}

export function useUpdateNodeTags() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({ nodeName, tags }: { nodeName: string; tags: string[] }) => 
      tagAPI.updateNodeTags(nodeName, tags),
    onSuccess: (_, variables) => reconcile(queryClient, "node.update", [
      tagQueryKeys.resourceTags("node", variables.nodeName),
    ]),
  });
}

// ========================================
// Tag System Hooks
// ========================================

export const tagQueryKeys = {
  categories: ["tagCategories"] as const,
  tags: ["tags"] as const,
  tagList: (categoryId?: number, search?: string) => ["tags", "list", { categoryId, search }] as const,
  tagStats: ["tags", "stats"] as const,
  resourceTags: (resourceType: string, resourceId: string, host?: string, project?: string) =>
    ["tags", "resource", resourceType, resourceId, host, project] as const,
  userVisibility: ["tags", "visibility"] as const,
};

/** Tag categories. They rarely change, so the cache times are long. */
export function useTagCategories(includeInactive = false) {
  return useQuery({
    queryKey: [...tagQueryKeys.categories, { includeInactive }],
    queryFn: () => tagAPI.listCategories(includeInactive),
    staleTime: 10 * 60 * 1000,
    gcTime: 30 * 60 * 1000,
    refetchOnWindowFocus: false,
  });
}

/** Tags, optionally filtered by category and search text. */
export function useTagList(params?: { categoryId?: number; search?: string }) {
  return useQuery({
    queryKey: tagQueryKeys.tagList(params?.categoryId, params?.search),
    queryFn: () => tagAPI.listTags({ category_id: params?.categoryId, search: params?.search }),
    staleTime: 5 * 60 * 1000,
    gcTime: 15 * 60 * 1000,
  });
}

export function useTagStats() {
  return useQuery({
    queryKey: tagQueryKeys.tagStats,
    queryFn: () => tagAPI.getStats(),
    staleTime: 2 * 60 * 1000,
    refetchInterval: 5 * 60 * 1000,
  });
}

export function useResourceTags(
  resourceType: "node" | "project" | "instance",
  resourceId: string,
  host?: string,
  project?: string,
  enabled = true
) {
  return useQuery({
    queryKey: tagQueryKeys.resourceTags(resourceType, resourceId, host, project),
    queryFn: () => tagAPI.getResourceTags(resourceType, resourceId, host, project),
    enabled: enabled && !!resourceId,
    staleTime: 60 * 1000,
  });
}

export function useUserTagVisibility() {
  return useQuery({
    queryKey: tagQueryKeys.userVisibility,
    queryFn: () => tagAPI.getUserVisibility(),
    staleTime: 5 * 60 * 1000,
    retry: 1, // A user may have no settings yet
  });
}

export function useCreateTagCategory() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (data: import("@/types/api").TagCategoryCreate) => tagAPI.createCategory(data),
    onSuccess: () => reconcile(queryClient, "tag.catalogue"),
  });
}

export function useUpdateTagCategory() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ categoryId, data }: { categoryId: number; data: import("@/types/api").TagCategoryUpdate }) =>
      tagAPI.updateCategory(categoryId, data),
    onSuccess: () => reconcile(queryClient, "tag.catalogue"),
  });
}

export function useCreateTag() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (data: import("@/types/api").TagCreate) => tagAPI.createTag(data),
    onSuccess: () => reconcile(queryClient, "tag.catalogue"),
  });
}

export function useUpdateTag() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ tagId, data }: { tagId: number; data: import("@/types/api").TagUpdate }) =>
      tagAPI.updateTag(tagId, data),
    onSuccess: () => reconcile(queryClient, "tag.catalogue"),
  });
}

export function useDeleteTag() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (tagId: number) => tagAPI.deleteTag(tagId),
    onSuccess: () => reconcile(queryClient, "tag.catalogue"),
  });
}

/** Replaces every tag on a resource. */
export function useSetResourceTags() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      resourceType,
      resourceId,
      tags,
      host,
      project,
    }: {
      resourceType: "node" | "project" | "instance";
      resourceId: string;
      tags: string[];
      host?: string;
      project?: string;
    }) => tagAPI.setResourceTags(resourceType, resourceId, tags, host, project),
    onSuccess: (_, variables) => reconcile(queryClient, "tag.resource", [
      tagQueryKeys.resourceTags(
        variables.resourceType,
        variables.resourceId,
        variables.host,
        variables.project,
      ),
    ]),
  });
}

/** Adds tags to a resource and keeps the existing ones. */
export function useAddResourceTags() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      resourceType,
      resourceId,
      tags,
      host,
      project,
    }: {
      resourceType: "node" | "project" | "instance";
      resourceId: string;
      tags: string[];
      host?: string;
      project?: string;
    }) => tagAPI.addResourceTags(resourceType, resourceId, tags, host, project),
    onSuccess: (_, variables) => reconcile(queryClient, "tag.resource", [
      tagQueryKeys.resourceTags(
        variables.resourceType,
        variables.resourceId,
        variables.host,
        variables.project,
      ),
    ]),
  });
}

export function useRemoveResourceTag() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      resourceType,
      resourceId,
      tagName,
      host,
      project,
    }: {
      resourceType: "node" | "project" | "instance";
      resourceId: string;
      tagName: string;
      host?: string;
      project?: string;
    }) => tagAPI.removeResourceTag(resourceType, resourceId, tagName, host, project),
    onSuccess: (_, variables) => reconcile(queryClient, "tag.resource", [
      tagQueryKeys.resourceTags(
        variables.resourceType,
        variables.resourceId,
        variables.host,
        variables.project,
      ),
    ]),
  });
}

export function useUpdateUserTagVisibility() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: (settings: import("@/types/api").UserTagVisibilitySettings) =>
      tagAPI.updateUserVisibility(settings),
    onSuccess: () => reconcile(queryClient, "tag.visibility"),
  });
}

/** Creates the default tag categories. */
export function useInitTagCategories() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: () => tagAPI.initCategories(),
    onSuccess: () => reconcile(queryClient, "tag.catalogue"),
  });
}

// Health Hook
export function useHealth() {
  return useQuery({
    queryKey: queryKeys.health,
    queryFn: healthCheck,
    refetchInterval: 60000,
    refetchIntervalInBackground: false,
    retry: 3,
  });
}

// ========================================
// LXD Features Hooks
// ========================================

// Warnings Hooks
// important: /warnings is mounted with require_partner(), so a tenant is answered 403. The
// gate lives here rather than at the call sites, so no consumer fires forbidden requests on a
// tenant's page load.
export function useWarnings(host?: string, options: { enabled?: boolean } = {}) {
  const { isPartner } = usePermissions();
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.warningsFor(scopeKey, host),
    queryFn: (read) => api.warnings.list(host, read),
    ...DYNAMIC_DATA_CONFIG,
    enabled: isAuthenticated && isPartner && (options.enabled ?? true),
    refetchInterval: 60000,
  });
}

// IPAM Hooks
export function useIPAM(host?: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.ipamFor(scopeKey, host),
    queryFn: (read) => api.ipam.list(host, read),
    enabled: isAuthenticated,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

// Storage Pools Hooks
// The pool LIST for one node, without the fleet-wide resources call.
//
// important: the two pool queries are separate caches of the same data, so both must be
// invalidated together; otherwise the create form's dropdown shows a stale list after a pool
// is created or deleted.
const STORAGE_POOL_LIST_KEY = "storagePoolList";

// important: anything that only needs the list uses this hook, which never pays for the
// fleet-wide capacity read. A failed capacity read must not read as "this node has no pools":
// the create form builds `devices.root` from the resolved pool and would refuse a valid create.
export function useStoragePoolList(
  host?: string,
  opts?: { enabled?: boolean; requestEpoch?: number },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: [STORAGE_POOL_LIST_KEY, scopeKey, host, opts?.requestEpoch ?? 0],
    queryFn: (read) => api.storagePools.list(host, read),
    // `enabled` lets a form that has no node yet skip the fleet-wide read it would otherwise
    // fire on mount. It defaults to true for the list pages.
    enabled: isAuthenticated && (opts?.enabled ?? true),
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

/** The storage pool list with its capacity, as the pools page reads it and the sidebar warms it. */
export async function readStoragePools(
  host: string | undefined,
  read: ReadOptions,
  includeCapacity: boolean,
) {
  // important: the capacity read is secondary and must not be able to fail the list. It fans
  // out to every cluster, so it is the likelier of the two to time out. `capacityFailed` lets
  // the surface tell a failed capacity read apart from a reading of nothing.
  // A Tenant is refused the capacity read (a pool's size counts every party's volumes), so it
  // is not asked rather than failed on every load.
  const [poolsData, resourcesData] = await Promise.all([
    api.storagePools.list(host, read) as Promise<Record<string, unknown>>,
    includeCapacity
      ? (api.storagePools.getResourcesAll(read) as Promise<Record<string, unknown> | null>)
          .then((value) => ({ ok: true as const, value }))
          .catch(() => ({ ok: false as const, value: null }))
      : Promise.resolve({ ok: true as const, value: null }),
  ]);
  const merged = {
    ...poolsData,
    capacityFailed: !resourcesData.ok,
    resources: (resourcesData.value as Record<string, unknown>)?.resources || {},
  };
  // If either half came from a stale cache entry, keep the mark so the delayed re-read replaces it.
  return carryStaleMark(resourcesData.value, carryStaleMark(poolsData, merged));
}

export function useStoragePools(
  host?: string,
  opts?: { enabled?: boolean; requestEpoch?: number },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const { isPartner } = usePermissions();
  const [fleetInterval] = useState(() => jitter(POLL_MS.fleet));
  return useRefreshableQuery({
    enabled: isAuthenticated && (opts?.enabled ?? true),
    queryKey: queryKeys.storagePoolsFor(scopeKey, host, opts?.requestEpoch),
    queryFn: (read) => readStoragePools(host, read, isPartner),
    // Matched to the 180s backend response cache: capacity and state move without
    // anyone acting in this console, so a manual refresh alone is not enough.
    refetchInterval: fleetInterval,
    refetchIntervalInBackground: false,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useStoragePool(name: string, host: string) {
  return useQuery({
    queryKey: ["storagePool", name, host],
    queryFn: () => api.storagePools.get(name, host),
    enabled: !!name && !!host,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useStoragePoolResources(name: string, host: string) {
  return useQuery({
    queryKey: ["storagePoolResources", name, host],
    queryFn: () => api.storagePools.getResources(name, host),
    enabled: !!name && !!host,
    ...DYNAMIC_DATA_CONFIG,
  });
}

export function useCreateStoragePool() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ data, host }: { data: any; host: string }) => api.storagePools.create(data, host),
    onSuccess: () => reconcile(queryClient, "storage.pool"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "storage.pool");
    },
  });
}

export function useDeleteStoragePool() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ name, host }: { name: string; host: string }) => 
      api.storagePools.delete(name, host),
    onSuccess: () => reconcile(queryClient, "storage.pool"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "storage.pool");
    },
  });
}

// Storage Volumes Hooks
export function useStorageVolumes(
  pool?: string,
  host?: string,
  opts?: { enabled?: boolean; requestEpoch?: number },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const [fleetInterval] = useState(() => jitter(POLL_MS.fleet));
  return useRefreshableQuery({
    queryKey: queryKeys.storageVolumesFor(scopeKey, pool, host, opts?.requestEpoch),
    enabled: isAuthenticated && (opts?.enabled ?? true),
    queryFn: (read) => api.storageVolumes.list(host, pool, read),
    // Matched to the 180s backend response cache: capacity and state move without
    // anyone acting in this console, so a manual refresh alone is not enough.
    refetchInterval: fleetInterval,
    refetchIntervalInBackground: false,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useStorageVolume(pool: string, type: string, name: string, host: string) {
  return useQuery({
    queryKey: ["storageVolume", pool, type, name, host],
    // important: the API takes (volumeType, name, host, pool), a different order from this
    // hook's (pool, type, name, host). Forwarding in hook order shifts every argument one slot.
    queryFn: () => api.storageVolumes.get(type, name, host, pool),
    enabled: !!pool && !!type && !!name && !!host,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useCreateStorageVolume() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ data, host }: { data: any; host: string }) => api.storageVolumes.create(data, host),
    onSuccess: () => reconcile(queryClient, "storage.volume"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "storage.volume");
    },
  });
}

export function useDeleteStorageVolume() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();

  return useMutation({
    // important: the API argument order differs from the hook's; see useStorageVolume above.
    mutationFn: ({
      pool,
      type,
      name,
      host,
      project,
      location,
    }: {
      pool: string;
      type: string;
      name: string;
      host: string;
      project?: string | null;
      location?: string | null;
    }) => api.storageVolumes.delete(type, name, host, pool, { project, location }),
    onSuccess: () => reconcile(queryClient, "storage.volume"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "storage.volume");
    },
  });
}

/**
 * Pin or release a NIC's fixed IPv4 on an instance that already exists.
 *
 * Invalidates the instance queries rather than patching them locally: the write can override a
 * profile-inherited device onto the instance, which changes `devices` as well as the address,
 * and only a re-read shows that.
 */
export function useSetNicAddress() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();

  return useMutation({
    mutationFn: ({
      instanceName,
      deviceName,
      host,
      project,
      ipv4Address,
    }: {
      instanceName: string;
      deviceName: string;
      host: string;
      project?: string;
      ipv4Address: string | null;
    }) =>
      api.instanceDevices.setNicAddress(instanceName, deviceName, {
        host,
        project,
        ipv4_address: ipv4Address,
      }),
    onSuccess: () => reconcile(queryClient, "instance.nic"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "instance.nic");
    },
  });
}

// Networks Hooks
/**
 * @param project omit for every project, each row naming the one that holds it. Pass one to
 *   get the set that project can use, which is what a picker needs: a project only
 *   holds its own networks when it sets features.networks, otherwise it sees default's.
 */
export function useNetworks(
  host?: string,
  project?: string,
  opts?: { enabled?: boolean; requestEpoch?: number },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const [fleetInterval] = useState(() => jitter(POLL_MS.fleet));
  return useRefreshableQuery({
    // important: the project belongs in the key. Without it React Query serves one project's
    // rows to another project's caller from cache.
    queryKey: queryKeys.networksFor(scopeKey, host, project, opts?.requestEpoch),
    enabled: isAuthenticated && (opts?.enabled ?? true),
    queryFn: (read) => api.networks.list(host, project, read),
    // Matched to the 180s backend response cache: capacity and state move without
    // anyone acting in this console, so a manual refresh alone is not enough.
    refetchInterval: fleetInterval,
    refetchIntervalInBackground: false,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useNetwork(name: string, host: string, project?: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: ["network", scopeKey, name, host, project ?? null],
    queryFn: () => api.networks.get(name, host, project),
    enabled: isAuthenticated && !!name && !!host,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useNetworkState(name: string, host: string, project?: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: ["networkState", scopeKey, name, host, project ?? null],
    queryFn: () => api.networks.getState(name, host, project),
    enabled: isAuthenticated && !!name && !!host,
    ...DYNAMIC_DATA_CONFIG,
  });
}

export function useCreateNetwork() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({ data, host, project }: { data: any; host: string; project?: string }) =>
      api.networks.create(data, host, project),
    onSuccess: () => reconcile(queryClient, "network.write"),
  });
}

export function useDeleteNetwork() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ name, host, project }: { name: string; host: string; project?: string }) =>
      api.networks.delete(name, host, project),
    onSuccess: () => reconcile(queryClient, "network.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "network.write");
    },
  });
}

// Network ACLs Hooks
/** @param project omit for every project. See useNetworks. */
export function useNetworkACLs(host?: string, project?: string) {
  return useRefreshableQuery({
    queryKey: queryKeys.networkAclsFor(host, project),
    queryFn: (read) => api.networkACLs.list(host, project, read),
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useNetworkACL(name: string, host: string, project?: string) {
  return useQuery({
    queryKey: ["networkACL", name, host, project ?? null],
    queryFn: () => api.networkACLs.get(name, host, project),
    enabled: !!name && !!host,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

/**
 * The read an edit dialog seeds from: always fresh, never retried, keyed by a nonce so a
 * Reload re-fetches rather than handing back the copy it is meant to replace.
 *
 * important: not useNetworkACL. That read is two minutes stale by design, and an edit that
 * seeds from a stale record carries a stale etag, so every save would be refused as a 412.
 */
export function useNetworkACLForEdit(
  name: string,
  host: string,
  project: string | undefined,
  nonce: number,
  enabled: boolean,
) {
  return useQuery({
    queryKey: ["networkACL", "edit", name, host, project ?? null, nonce],
    queryFn: () => api.networkACLs.get(name, host, project),
    enabled: enabled && !!name && !!host,
    staleTime: 0,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    // A reconnect must not re-read underneath an edit in progress: the re-seed would drop the
    // operator's changes without the stale notice this dialog exists to show.
    refetchOnReconnect: false,
  });
}

export function useCreateNetworkACL() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ data, host, project }: { data: any; host: string; project?: string }) =>
      api.networkACLs.create(data, host, project),
    onSuccess: () => reconcile(queryClient, "network-acl.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "network-acl.write");
    },
  });
}

export function useDeleteNetworkACL() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ name, host, project }: { name: string; host: string; project?: string }) =>
      api.networkACLs.delete(name, host, project),
    onSuccess: () => reconcile(queryClient, "network-acl.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "network-acl.write");
    },
  });
}

export function useUpdateNetworkACL() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();

  return useMutation({
    mutationFn: ({
      name,
      host,
      data,
      project,
      etag,
    }: {
      name: string;
      host: string;
      data: any;
      project?: string;
      /** From useNetworkACLForEdit; the write is refused with 412 if the ACL changed since. */
      etag?: string | null;
    }) => api.networkACLs.update(name, host, data, project, etag),
    onSuccess: () => reconcile(queryClient, "network-acl.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "network-acl.write");
    },
  });
}

// Profiles Hooks
/** @param project omit for every project. See useNetworks. */
export function useProfiles(host?: string, project?: string, opts?: { enabled?: boolean }) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.profilesFor(scopeKey, host, project),
    enabled: isAuthenticated && (opts?.enabled ?? true),
    queryFn: (read) => api.profiles.list(host, project, read),
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useProfile(
  name: string,
  host: string,
  project?: string,
  opts?: { enabled?: boolean; requestEpoch?: number },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: [
      "profile",
      scopeKey,
      name,
      host,
      project ?? null,
      opts?.requestEpoch ?? 0,
    ],
    queryFn: ({ signal }) => api.profiles.get(name, host, project, { signal }),
    enabled: isAuthenticated && !!name && !!host && (opts?.enabled ?? true),
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

/**
 * The read an edit dialog seeds from: always fresh, never retried, keyed by a nonce so a
 * Reload re-fetches rather than handing back the copy it is meant to replace. Same reasoning
 * as useNetworkACLForEdit: the stale read above would carry a stale etag into every save.
 */
export function useProfileForEdit(
  name: string,
  host: string,
  project: string | undefined,
  nonce: number,
  enabled: boolean,
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: ["profile", scopeKey, "edit", name, host, project ?? null, nonce],
    queryFn: ({ signal }) => api.profiles.get(name, host, project, { signal }),
    enabled: isAuthenticated && enabled && !!name && !!host,
    staleTime: 0,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    // A reconnect must not re-read underneath an edit in progress: the re-seed would drop the
    // operator's changes without the stale notice this dialog exists to show.
    refetchOnReconnect: false,
  });
}

export function useCreateProfile() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ data, host, project }: { data: ProfileCreateRequest; host: string; project?: string }) =>
      api.profiles.create(data, host, project),
    onSuccess: () => reconcile(queryClient, "profile.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "profile.write");
    },
  });
}

export function useUpdateProfile() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();

  return useMutation({
    mutationFn: ({
      name,
      host,
      project,
      data,
      etag,
    }: {
      name: string;
      host: string;
      project?: string;
      data: ProfileUpdateRequest;
      /** From useProfileForEdit; the write is refused with 412 if the profile changed since. */
      etag?: string | null;
    }) => api.profiles.update(name, host, data, project, etag),
    onSuccess: () => reconcile(queryClient, "profile.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "profile.write");
    },
  });
}

export function useDeleteProfile() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ name, host, project }: { name: string; host: string; project?: string }) =>
      api.profiles.delete(name, host, project),
    onSuccess: () => reconcile(queryClient, "profile.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "profile.write");
    },
  });
}

// Instances Hooks (alternative to VMs for LXD terminology)
export function useInstances(
  host?: string,
  opts?: {
    realtime?: boolean;
    enabled?: boolean;
    project?: string;
    verifyFresh?: boolean;
    transientRetries?: number;
  },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const queryClient = useQueryClient();
  return useRefreshableQuery({
    queryKey: queryKeys.instancesFor(scopeKey, host, opts?.project),
    queryFn: (read) =>
      readInstanceList(queryClient, scopeKey, () =>
        api.instances.list(host, undefined, undefined, undefined, undefined, {
          ...read,
          project: opts?.project,
        }),
      ),
    ...DYNAMIC_DATA_CONFIG,
    enabled: isAuthenticated && (opts?.enabled ?? true),
    ...(opts?.verifyFresh ? { staleTime: 0, refetchOnMount: "always" as const } : {}),
    ...(opts?.transientRetries !== undefined
      ? {
          // Picker reads can briefly race process startup while the connection healer fills
          // this worker's in-memory client cache. Retry only transient failures and keep auth,
          // validation, missing-target and rate-limit responses terminal.
          retry: (failureCount: number, error: unknown) =>
            !(
              error instanceof APIError &&
              [400, 401, 403, 404, 409, 422, 429].includes(error.status)
            ) && failureCount < opts.transientRetries!,
          retryDelay: (attemptIndex: number) => Math.min(500 * 2 ** attemptIndex, 2000),
        }
      : {}),
    // Polls at the 30s backend TTL so new instances and status transitions show without a
    // manual refresh. With `realtime` (the instances page) the LXD events stream keeps the list
    // current (see useInstanceStream) and this query only provides the initial snapshot.
    refetchInterval: opts?.realtime ? false : POLL_MS.active,
    refetchIntervalInBackground: false,
  });
}

// ON_DEMAND_CONFIG: read when a person opens a dialog or menu, without polling. Some callers start
// from a partial summary (ex; the Monitoring Top Consumers rows carry only what the chart needs)
// and use this to hydrate it before rendering the full configuration.
//
// important: `enabled` is re-asserted AFTER the spread. ON_DEMAND_CONFIG sets enabled false,
// so spreading it last would silently disable every caller.
export function useInstance(name: string, host: string, enabled = true, project?: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const effectiveProject = project || "default";
  return useQuery({
    queryKey: queryKeys.instanceDetail(scopeKey, host, effectiveProject, name),
    queryFn: ({ signal }) => api.instances.get(name, host, effectiveProject, { signal }),
    ...ON_DEMAND_CONFIG,
    enabled: isAuthenticated && enabled && !!name && !!host,
    // important: both re-asserted after the spread. This payload completes a partial summary,
    // so every opening revalidates it while the cached detail remains available immediately.
    staleTime: 0,
    refetchOnMount: "always",
  });
}

export function useCreateInstance() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({
      data,
      idempotencyKey,
    }: {
      data: InstanceCreateRequest;
      idempotencyKey: string;
    }) => api.instances.create(data, idempotencyKey),
    onSuccess: () => reconcile(queryClient, "instance.create"),
  });
}

export function usePreflightInstanceCreate() {
  return useMutation({
    mutationFn: (data: InstanceCreateRequest) =>
      api.instances.preflightCreate(data),
  });
}

/** Server-resolved shared/exclusive write policy. Advanced controls fail closed without it. */
export function useInstanceWritePolicy(
  host: string,
  opts?: { enabled?: boolean; requestEpoch?: number },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: [
      ...queryKeys.instanceWritePolicy(scopeKey, host),
      opts?.requestEpoch ?? 0,
    ],
    queryFn: ({ signal }) => api.instances.getWritePolicy(host, { signal }),
    enabled: isAuthenticated && !!host && (opts?.enabled ?? true),
    staleTime: 0,
    retry: 1,
    refetchOnMount: "always",
    refetchOnReconnect: true,
    refetchOnWindowFocus: false,
  });
}

/** Fresh, uncached specification read that seeds the edit dialog. */
export function useInstanceSpecificationForEdit(
  name: string,
  host: string,
  project: string,
  nonce: number,
  enabled: boolean,
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: queryKeys.instanceSpecification(
      scopeKey,
      host,
      project,
      name,
      nonce,
    ),
    queryFn: ({ signal }) =>
      api.instances.getSpecification(name, host, project, { signal }),
    enabled: isAuthenticated && enabled && !!name && !!host,
    staleTime: 0,
    gcTime: 0,
    retry: false,
    refetchOnReconnect: false,
    refetchOnWindowFocus: false,
  });
}

export function usePreflightInstanceSpecification() {
  return useMutation({
    mutationFn: ({
      name,
      data,
    }: {
      name: string;
      data: InstanceSpecificationPreflightRequest;
    }) => api.instances.preflightSpecification(name, data),
  });
}

export function useUpdateInstanceSpecification() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      name,
      data,
      etag,
      idempotencyKey,
    }: {
      name: string;
      data: InstanceSpecificationUpdateRequest;
      etag: string;
      idempotencyKey: string;
    }) => api.instances.updateSpecification(name, data, etag, idempotencyKey),
    onSuccess: () => reconcile(queryClient, "instance.specification"),
  });
}

const TERMINAL_INSTANCE_OPERATION = new Set([
  "success",
  "failure",
  "partial",
]);

export function useInstanceOperationJob(jobId: string | null, enabled = true) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const queryClient = useQueryClient();
  const reconciledTerminal = useRef<string | null>(null);
  const query = useQuery({
    queryKey: queryKeys.instanceOperation(scopeKey, jobId ?? ""),
    queryFn: ({ signal }) => api.instances.getOperation(jobId!, { signal }),
    enabled: isAuthenticated && enabled && !!jobId,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      if (status && TERMINAL_INSTANCE_OPERATION.has(status)) return false;
      return status === "unknown" ? 10_000 : 2_000;
    },
    refetchIntervalInBackground: false,
    retry: (failureCount, error) => {
      if (error instanceof APIError && (error.status === 401 || error.status === 403)) {
        return false;
      }
      return failureCount < 2;
    },
    refetchOnReconnect: true,
    refetchOnWindowFocus: true,
  });
  const status = query.data?.status;
  useEffect(() => {
    if (!jobId || !status || !TERMINAL_INSTANCE_OPERATION.has(status)) return;
    const terminalKey = `${scopeKey}:${jobId}:${status}`;
    if (reconciledTerminal.current === terminalKey) return;
    reconciledTerminal.current = terminalKey;
    const impact = query.data?.kind === "create"
      ? "instance.create"
      : "instance.specification";
    void (async () => {
      await reconcileMutationImpact(queryClient, impact).catch(() => undefined);
      if (!isAuthActorSynchronized(scopeKey)) return;
      // This authoritative read must be the last list write after invalidation-triggered refetches.
      await reconcileInstanceFleet(queryClient, scopeKey, { fresh: true }).catch(() => undefined);
    })();
  }, [jobId, query.data?.kind, queryClient, scopeKey, status]);
  return query;
}

// Instance Action Mutations (using vmAPI)
export function useStartInstance() {
  const queryClient = useQueryClient();
  
  return useMutation({
    // important: the project travels with the request. A name is unique per project, not per
    // host, and the backend resolves the instance strictly in the given project: omitting it
    // 404s on any instance outside `default`.
    mutationFn: ({ name, host, project }: { name: string; host: string; project?: string }) =>
      api.vms.start(name, { host, project }),
    onSuccess: () => {
      refreshInstanceQueries(queryClient);
    },
  });
}

export function useStopInstance() {
  const queryClient = useQueryClient();

  return useMutation({
    // `force` power-cycles instead of a graceful ACPI shutdown, for a VM with no OS
    // installed or sitting at a boot menu, which cannot answer ACPI.
    mutationFn: ({ name, host, force, project }: { name: string; host: string; force?: boolean; project?: string }) =>
      api.vms.stop(name, { host, force, timeout: 30, project }),
    onSuccess: () => {
      refreshInstanceQueries(queryClient);
    },
  });
}

export function useRestartInstance() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ name, host, force, project }: { name: string; host: string; force?: boolean; project?: string }) =>
      api.vms.restart(name, { host, force, timeout: 30, project }),
    onSuccess: () => {
      refreshInstanceQueries(queryClient);
    },
  });
}

/**
 * A delete whose answer never arrived (a gateway or client timeout) may still be running on the
 * cluster: the backend waits up to 300 s for LXD, a force stop first can make it longer.
 */
export function isDeleteOutcomeUnknown(error: unknown): boolean {
  return isWriteOutcomeUnknown(error);
}

const UNKNOWN_DELETE_FOLLOW_MS = 10 * 60_000;
const UNKNOWN_DELETE_POLL_MS = 15_000;

/**
 * Keep the row hidden while a delete of unknown outcome may still be running, and settle it from
 * the exact instance read: gone means deleted, still there at the deadline means it was not.
 */
async function followUnknownDelete(
  queryClient: QueryClient,
  identity: InstanceIdentity,
  rollback: InstanceDeleteRollback | undefined,
): Promise<void> {
  const deadline = Date.now() + UNKNOWN_DELETE_FOLLOW_MS;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, UNKNOWN_DELETE_POLL_MS));
    if (!isAuthActorSynchronized(identity.actorScope)) return;
    try {
      await api.instances.get(identity.name, identity.host, identity.project);
    } catch (error) {
      if (!(error instanceof APIError && error.status === 404)) continue;
      settleInstanceDelete(queryClient, identity);
      removeInstanceDetails(queryClient, identity.actorScope, identity.name, identity.host, identity.project);
      await reconcile(queryClient, "instance.delete");
      return;
    }
  }
  if (!isAuthActorSynchronized(identity.actorScope)) return;
  restoreExactInstanceRollback(queryClient, rollback);
  void reconcileInstanceFleet(queryClient, identity.actorScope, { fresh: true }).catch(() => undefined);
}

/**
 * Delete one exact instance. Used by the Instances table and the Overview project cards.
 *
 * The row leaves the lists at once and a pending-delete entry keeps it out while the DELETE
 * runs (the backend holds it open until LXD has finished), so a lifecycle event or a poll
 * that read the instance before then cannot put it back. On success the entry settles and
 * one fleet read replaces every list; the backend cleared its caches before answering, so an
 * unforced read is already current and does not spend the forced-refresh budget.
 */
export function useDeleteInstance() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  const identityOf = (variables: { name: string; host: string; project?: string }) => ({
    actorScope: scopeKey,
    name: variables.name,
    host: variables.host,
    project: normalizeProject(variables.project),
  });

  return useMutation({
    mutationFn: ({ name, host, force, project }: { name: string; host: string; force?: boolean; project?: string }) =>
      api.vms.delete(name, host, force, project),
    onMutate: (variables) =>
      optimisticallyRemoveExactInstance(queryClient, identityOf(variables)).then((rollback) => ({ rollback })),
    onError: (error, variables, context) => {
      if (!isAuthActorSynchronized(scopeKey)) return;
      if (isDeleteOutcomeUnknown(error)) {
        void followUnknownDelete(queryClient, identityOf(variables), context?.rollback).catch(
          () => undefined,
        );
        return;
      }
      restoreExactInstanceRollback(queryClient, context?.rollback);
      void reconcileInstanceFleet(queryClient, scopeKey, { fresh: true }).catch(
        () => undefined,
      );
    },
    onSuccess: async (_data, variables) => {
      settleInstanceDelete(queryClient, identityOf(variables));
      // A failed create's placeholder for this instance has nothing left to report.
      removePendingCreate(scopeKey, keyFor(variables.host, normalizeProject(variables.project), variables.name));
      removeInstanceDetails(
        queryClient,
        scopeKey,
        variables.name,
        variables.host,
        variables.project,
      );
      await reconcile(queryClient, "instance.delete");
      if (!isAuthActorSynchronized(scopeKey)) return;
      void reconcileInstanceFleet(queryClient, scopeKey, { fresh: false }).catch(
        () => undefined,
      );
    },
  });
}

// Server Info Hooks
export function useServerInfo(host?: string, enabled = true) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.serverInfoFor(scopeKey, host),
    queryFn: (read) => api.server.list(host, read),
    ...STATIC_DATA_CONFIG,
    enabled: isAuthenticated && enabled,
  });
}

export function useServerResources(host: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: ["serverResources", scopeKey, host],
    queryFn: () => api.server.getResources(host),
    enabled: isAuthenticated && !!host,
    ...DYNAMIC_DATA_CONFIG,
  });
}

// Identities Hooks
export function useIdentities(host?: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.identitiesFor(scopeKey, host),
    queryFn: (read) => api.identities.list(host, read),
    enabled: isAuthenticated,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useIdentity(id: string, host: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: ["identity", scopeKey, id, host],
    queryFn: () => api.identities.get(id, host),
    enabled: isAuthenticated && !!id && !!host,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useDeleteIdentity() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ authType, identityId, host }: { authType: string; identityId: string; host: string }) => 
      api.identities.delete(authType, identityId, host),
    onSuccess: () => reconcile(queryClient, "identity.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "identity.write");
    },
  });
}

// Groups Hooks
export function useGroups(host?: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.groupsFor(scopeKey, host),
    queryFn: (read) => api.groups.list(host, read),
    enabled: isAuthenticated,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useGroup(name: string, host: string) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useQuery({
    queryKey: ["group", scopeKey, name, host],
    queryFn: () => api.groups.get(name, host),
    enabled: isAuthenticated && !!name && !!host,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useCreateGroup() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ data, host }: { data: any; host: string }) => 
      api.groups.create(data, host),
    onSuccess: () => reconcile(queryClient, "group.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "group.write");
    },
  });
}

export function useUpdateGroup() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ name, data, host }: { name: string; data: any; host: string }) => 
      api.groups.update(name, data, host),
    onSuccess: () => reconcile(queryClient, "group.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "group.write");
    },
  });
}

export function useAddIdentityToGroup() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ groupName, authType, identityId, host }: { 
      groupName: string; 
      authType: "tls" | "oidc"; 
      identityId: string; 
      host: string 
    }) => api.groups.addIdentity(groupName, authType, identityId, host),
    onSuccess: () => reconcile(queryClient, "group.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "group.write");
    },
  });
}

export function useRemoveIdentityFromGroup() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ groupName, authType, identityId, host }: { 
      groupName: string; 
      authType: string; 
      identityId: string; 
      host: string 
    }) => api.groups.removeIdentity(groupName, authType, identityId, host),
    onSuccess: () => reconcile(queryClient, "group.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "group.write");
    },
  });
}

export function useDeleteGroup() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  
  return useMutation({
    mutationFn: ({ name, host }: { name: string; host: string }) => 
      api.groups.delete(name, host),
    onSuccess: () => reconcile(queryClient, "group.write"),
    onError: (error) => {
      if (isWriteOutcomeUnknown(error)) followUnknownWrite(queryClient, scopeKey, "group.write");
    },
  });
}

// Cluster Members Hooks
export function useClusterMembers(node: string) {
  const [fleetInterval] = useState(() => jitter(POLL_MS.fleet));
  return useRefreshableQuery({
    queryKey: ["clusterMembers", node],
    queryFn: (read) => api.clusterMembers.list(node, read),
    // Matched to the 180s backend response cache: capacity and state move without
    // anyone acting in this console, so a manual refresh alone is not enough.
    refetchInterval: fleetInterval,
    refetchIntervalInBackground: false,
    enabled: !!node,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useClusterMember(node: string, memberName: string) {
  return useQuery({
    queryKey: ["clusterMember", node, memberName],
    queryFn: () => api.clusterMembers.get(node, memberName),
    enabled: !!node && !!memberName,
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

export function useMemberResources(
  node: string,
  memberName: string,
  opts?: { enabled?: boolean },
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.memberResources(scopeKey, node, memberName),
    // `read` forwards the fresh flag, which getResources needs to reach the extended fan-out
    // budget.
    queryFn: (read) => api.clusterMembers.getResources(node, memberName, read),
    // Gated so a closed modal stops polling. The backend caches this for 60s and the interval
    // matches it: anything faster returns the same body.
    enabled: isAuthenticated && (opts?.enabled ?? true) && !!node && !!memberName,
    staleTime: 30 * 1000,
    gcTime: 5 * 60 * 1000,
    refetchInterval: backingOffInterval(POLL_MS.attended),
    refetchIntervalInBackground: false,
  });
}

// Clusters Hooks
export function useClusters(fresh: boolean = false) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const [fleetInterval] = useState(() => jitter(POLL_MS.fleet));
  return useRefreshableQuery({
    queryKey: queryKeys.clustersFor(scopeKey, fresh),
    queryFn: ({ fresh: manual, signal }) =>
      api.clusters.list(fresh || manual, { signal }),
    enabled: isAuthenticated,
    // Matched to the 180s backend response cache: capacity and state move without
    // anyone acting in this console, so a manual refresh alone is not enough.
    refetchInterval: fleetInterval,
    refetchIntervalInBackground: false,
    ...SEMI_STATIC_DATA_CONFIG,
    // A 30 s window rather than refetchOnMount "always": every register, delete, certificate,
    // location and auth-check invalidates the "clusters" family (lib/mutation-coherence.ts), so
    // "always" would only add a request on every quick hop between pages.
    staleTime: 30 * 1000,
    refetchOnMount: true,
  });
}

export function useCluster(clusterId: string) {
  return useQuery({
    queryKey: ["cluster", clusterId],
    queryFn: () => api.clusters.get(clusterId),
    enabled: !!clusterId,
    ...SEMI_STATIC_DATA_CONFIG,
    refetchOnMount: true,
  });
}

export function useRegisterCluster() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: (data: ClusterRegisterRequest) => api.clusters.register(data),
    onSuccess: () => reconcile(queryClient, "cluster.register"),
  });
}

export function useCheckClusterAuth() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: (clusterId: string) => api.clusters.checkAuth(clusterId),
    onSuccess: () => reconcile(queryClient, "cluster.auth-check"),
  });
}

export function useDeleteCluster() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: (clusterId: string) => api.clusters.delete(clusterId),
    onSuccess: () => reconcile(queryClient, "cluster.delete"),
  });
}

export function useRegenerateCert() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({ clusterId, lifetime }: { clusterId: string; lifetime?: CertificateLifetime }) =>
      api.clusters.regenerateCert(clusterId, lifetime),
    onSuccess: () => reconcile(queryClient, "cluster.certificate"),
  });
}

export function useUpdateClusterLocation() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: ({ clusterId, location }: { clusterId: string; location: any }) => 
      api.clusters.updateLocation(clusterId, location),
    onSuccess: () => reconcile(queryClient, "cluster.location"),
  });
}

export function useFacilitySuggestions() {
  return useQuery({
    queryKey: ["facilities"],
    queryFn: () => api.clusters.getFacilities(),
    staleTime: 300000, // Facility data rarely changes
  });
}

// ========== Monitoring Hooks ==========

/**
 * The monitoring dashboard. `polling` is false while the admin WebSocket pushes each collection.
 *
 * Polls at 30 s, the server's cadence: the response is cached for 35 s and rebuilt by a collector
 * every 30 s, so a faster poll returns the same body.
 */
export function useMonitoringDashboard(enabled: boolean = true, polling: boolean = true) {
  const scopeKey = useMonitoringScopeKey();
  return useRefreshableQuery({
    queryKey: queryKeys.monitoringDashboardFor(scopeKey),
    queryFn: (read) => api.monitoring.getDashboard(read),
    enabled,
    refetchInterval: polling ? POLL_MS.active : false,
    staleTime: 5000,
    refetchOnWindowFocus: polling,
    refetchIntervalInBackground: false,
    retry: 3,
    retryDelay: (attemptIndex) => Math.min(1000 * 2 ** attemptIndex, 10000),
  });
}

export function useMonitoringNodeMetrics(nodeName: string, enabled: boolean = true) {
  const scopeKey = useMonitoringScopeKey();
  return useQuery({
    queryKey: ["monitoring", "node", scopeKey, nodeName],
    queryFn: () => api.monitoring.getNodeMetrics(nodeName),
    enabled: enabled && !!nodeName,
    refetchInterval: 10000,
    refetchIntervalInBackground: false,
    staleTime: 5000,
  });
}

/**
 * Chart history for the last `windowSeconds`.
 *
 * The other ranges are not prefetched: each history read parses the stored history on the
 * server, and warming five ranges on every page load costs five parses for ranges not on screen.
 */
export function useMonitoringHistory(
  windowSeconds: number = DEFAULT_HISTORY_WINDOW_SECONDS,
  enabled: boolean = true,
) {
  const queryClient = useQueryClient();
  const scopeKey = useMonitoringScopeKey();

  return useQuery({
    queryKey: ["monitoring", "history", scopeKey, windowSeconds],
    queryFn: () => api.monitoring.getHistory(windowSeconds),
    enabled,
    refetchInterval: POLL_MS.active, // one new point per collection: the sweep, then a 30 s pause
    staleTime: 30000,
    gcTime: 600000, // keep visited ranges for fast switching back
    refetchIntervalInBackground: false,
    retry: 2,
    retryDelay: (attemptIndex) => Math.min(1000 * 2 ** attemptIndex, 5000),
    placeholderData: (previousData) => {
      // Keep the previous data on screen while fetching.
      if (previousData) return previousData;
      // Cross-range fallback: the closest range already cached
      const nearest = HISTORY_WINDOWS.map((range) => range.seconds)
        .filter((seconds) => seconds !== windowSeconds)
        .sort((a, b) => Math.abs(a - windowSeconds) - Math.abs(b - windowSeconds));
      for (const seconds of nearest) {
        const cached = queryClient.getQueryData<MetricsHistoryPoint[]>([
          "monitoring",
          "history",
          scopeKey,
          seconds,
        ]);
        if (cached && cached.length > 0) return cached;
      }
      return undefined;
    },
  });
}

// ========== Certificate Management Hooks ==========

export function useCertificates() {
  return useRefreshableQuery({
    queryKey: ["certificates"],
    queryFn: (read) => api.certificates.list(read),
    refetchInterval: 60000,
    staleTime: 30000,
  });
}

/** What the certificate lifetime picker offers; the dates count from the moment of the read. */
export function useCertificateLifetimes(enabled = true) {
  return useQuery({
    queryKey: ["certificate-lifetimes"],
    queryFn: () => api.clusters.certificateLifetimes(),
    enabled,
    staleTime: 60_000,
  });
}

/**
 * Where a new cluster can belong. Read again each time the page opens: somebody else can add the
 * caller to an organization, and the page names the destination before anything is registered.
 */
export function useRegistrationOrganizations() {
  return useQuery({
    queryKey: ["registration-organizations"],
    queryFn: () => api.clusters.registrationOrganizations(),
    staleTime: 0,
  });
}

export function useCertificate(clusterId: string) {
  return useQuery({
    queryKey: ["certificate", clusterId],
    queryFn: () => api.certificates.get(clusterId),
    enabled: !!clusterId,
    staleTime: 30000,
  });
}

export function useInitiateCertRenewal() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: (request: CertificateRenewalRequest) => api.certificates.initiateRenewal(request),
    onSuccess: () => reconcile(queryClient, "cluster.certificate"),
  });
}

export function useVerifyCertRenewal() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: (request: { cluster_id: string; pending_cert_id?: string }) => 
      api.certificates.verifyRenewal(request),
    onSuccess: () => reconcile(queryClient, "cluster.certificate"),
  });
}

export function useCancelPendingCert() {
  const queryClient = useQueryClient();
  
  return useMutation({
    mutationFn: (clusterId: string) => api.certificates.cancelPending(clusterId),
    onSuccess: () => reconcile(queryClient, "cluster.certificate"),
  });
}

/** The pending certificate behind a row's Verify, fetched only while the dialog shows it. */
export function usePendingCertificate(clusterId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: ["certificate", clusterId, "pending"],
    queryFn: () => api.certificates.getPending(clusterId as string),
    enabled: enabled && !!clusterId,
    staleTime: 0,
    retry: false,
  });
}

export function useRemoveSupersededTrust() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: ({ clusterId, fingerprint }: { clusterId: string; fingerprint?: string }) =>
      api.certificates.removeTrust(clusterId, fingerprint),
    onSuccess: () => reconcile(queryClient, "cluster.certificate"),
  });
}

export function useSystemWarnings(options: { enabled?: boolean } = {}) {
  // The same 403 as useWarnings: /warnings/system/all sits behind require_partner().
  const { isPartner } = usePermissions();
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    enabled: isAuthenticated && isPartner && (options.enabled ?? true),
    queryKey: queryKeys.systemWarningsFor(scopeKey),
    // `read` carries `fresh`, so the second half of "Refresh all" on the warnings page makes a
    // new read instead of reusing the one in flight.
    queryFn: (read) => api.certificates.getSystemWarnings(read),
    refetchInterval: 60000,
    staleTime: 30000,
  });
}

// Regions Hooks
export function useRegionsOverview() {
  return useRefreshableQuery({
    queryKey: queryKeys.regionsOverview,
    queryFn: (read) => api.regions.getOverview(read),
    refetchInterval: 120000,
    staleTime: 60000,
  });
}

export function useRegionDetails(regionId: string) {
  return useQuery({
    queryKey: ["regions", regionId],
    queryFn: () => api.regions.getRegion(regionId),
    enabled: !!regionId,
    staleTime: 60000,
  });
}

// Snapshot Hooks
//
// Snapshots change only when someone acts on them or LXD's own schedule fires, so they read on
// the semi-static cadence rather than the dynamic one. `enabled` is the caller's, because the
// per-instance list lives behind a dialog tab and polling it while the operator reads a
// different panel is wasted fan-out against the cluster.
export function useInstanceSnapshots(
  instanceName: string,
  host: string,
  project = "default",
  enabled = true,
  verifyFresh = false,
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  const queryClient = useQueryClient();
  return useRefreshableQuery({
    queryKey: queryKeys.instanceSnapshots(scopeKey, host, project, instanceName),
    // `fresh` is not forwarded: it bypasses a backend response cache, and the snapshot routes
    // have none. Sending it would spend the shared 12-per-minute cache-bypass budget that the
    // cached surfaces need. The signal is forwarded, so a change of actor or target cannot land
    // a stale row.
    queryFn: ({ signal }) => readSnapshotList(
      queryClient,
      scopeKey,
      () => api.snapshots.list(instanceName, host, project, { signal }),
      { host, project },
    ),
    ...SEMI_STATIC_DATA_CONFIG,
    ...(verifyFresh ? { staleTime: 0, refetchOnMount: "always" as const } : {}),
    // After the spread: the preset carries its own `enabled` and would otherwise re-enable a
    // query the caller gated on the active tab.
    enabled: isAuthenticated && enabled && !!instanceName && !!host,
  });
}

/**
 * What a restore of one snapshot can do on its instance's storage, read each time the dialog
 * opens. A failed read leaves the dialog as it was: the server enforces the same plan.
 */
export function useSnapshotRestorePlan(
  target: { host: string; project: string; instance: string; snapshot: string },
  enabled: boolean,
) {
  const { scopeKey } = useActorQueryScope();
  return useQuery({
    queryKey: ["snapshotRestorePlan", scopeKey, target.host, target.project, target.instance, target.snapshot],
    queryFn: ({ signal }) =>
      api.snapshots.restorePlan(target.instance, target.snapshot, target.host, target.project, { signal }),
    enabled,
    staleTime: 0,
    gcTime: 0,
    retry: false,
  });
}

/**
 * Snapshots across the fleet, or narrowed to one cluster and project.
 *
 * Undefined for either argument means "all", the page's default. Narrowing to BOTH makes the
 * backend measure sizes, so it is the only scope change that costs a request. There is no
 * `enabled` gate: the page returns before it mounts the component that calls this, which keeps a
 * tenant's deep link from firing a request before the redirect.
 */
export function useFleetSnapshots(host?: string, project?: string) {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.fleetSnapshotsFor(host, project),
    // The read options are forwarded so Refresh bypasses the /snapshots response cache. A row a
    // delete already took away stays away even if this read started before it.
    queryFn: (opts) => readSnapshotList(queryClient, scopeKey, () => api.snapshots.listFleet(host, project, opts)),
    ...SEMI_STATIC_DATA_CONFIG,
  });
}

// ── snapshot schedules ─────────────────────────────────────────────────────────────────────────

/** Every schedule the caller's organization can see, optionally narrowed to one instance. */
export function useSnapshotSchedules(
  filters: { host?: string; project?: string; instance?: string } = {},
  enabled = true,
) {
  const { scopeKey, isAuthenticated } = useActorQueryScope();
  return useRefreshableQuery({
    queryKey: queryKeys.snapshotSchedules(
      scopeKey,
      filters.host,
      filters.project,
      filters.instance,
    ),
    queryFn: (opts) => api.snapshotSchedules.list(filters, opts),
    ...SEMI_STATIC_DATA_CONFIG,
    // After the spread: the preset carries its own `enabled` and its own `retry`.
    enabled: isAuthenticated && enabled,
    // A 404 means the schedule routes are not mounted, the documented default
    // (SNAPSHOT_SCHEDULES_ENABLED is off unless set). The shared preset retries a 404, so every
    // snapshots page and instance Snapshots tab would spend three requests on a permanent answer.
    retry: (failureCount: number, error: unknown) =>
      error instanceof APIError && error.status === 404
        ? false
        : SEMI_STATIC_DATA_CONFIG.retry(failureCount, error),
  });
}

export function useCreateSnapshotSchedule() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: import("@/types/api").SnapshotScheduleCreateRequest) =>
      api.snapshotSchedules.create(body),
    onSuccess: () => reconcile(queryClient, "snapshot.schedule"),
  });
}

export function useUpdateSnapshotSchedule() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      body,
    }: {
      id: number;
      body: import("@/types/api").SnapshotScheduleUpdateRequest;
    }) =>
      api.snapshotSchedules.update(id, body),
    onSuccess: () => reconcile(queryClient, "snapshot.schedule"),
  });
}

export function usePauseSnapshotSchedule() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.snapshotSchedules.pause(id),
    onSuccess: () => reconcile(queryClient, "snapshot.schedule"),
  });
}

export function useResumeSnapshotSchedule() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.snapshotSchedules.resume(id),
    onSuccess: () => reconcile(queryClient, "snapshot.schedule"),
  });
}

export function useRunSnapshotScheduleNow() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.snapshotSchedules.runNow(id),
    retry: false,
    onSuccess: () => reconcile(queryClient, "snapshot.schedule-run"),
  });
}

export function useDeleteSnapshotSchedule() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: number) => api.snapshotSchedules.remove(id),
    onSuccess: () => reconcile(queryClient, "snapshot.schedule"),
  });
}

export function useCreateSnapshot() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  return useMutation({
    mutationFn: ({ instanceName, body }: { instanceName: string; body: SnapshotCreateRequest }) =>
      api.snapshots.create(instanceName, body),
    // A timed-out POST can still have reached LXD. Retrying it can create a second restore point.
    retry: false,
    onSuccess: (result, { instanceName, body }) => {
      const project = body.project || "default";
      void (async () => {
        // The slice read is one cluster and one project, so the new row shows in about a
        // second instead of after the fleet read that lists every cluster.
        const settled = result.status === "succeeded";
        if (settled) await refreshSnapshotSlice(queryClient, scopeKey, body.host, project);
        const reconciled = reconcileSnapshotState(queryClient, scopeKey);
        // A settled answer is final, so its operation is not followed; following it would run
        // the forced fleet reconcile a second time.
        if (settled || !result.operation_id) {
          await reconciled;
          return;
        }
        // important: followed at once, beside the reconcile rather than after it. LXD drops a
        // finished operation shortly after it ends (a read 10 s later can answer 404), so a
        // follow that first waits for the fleet read loses the verdict.
        const { verdict } = await reconcileSnapshotOperation(
          queryClient, scopeKey, result.operation_id,
          { host: body.host, project, instance: instanceName },
        );
        await reconciled;
        if (verdict === "success") {
          await refreshSnapshotSlice(queryClient, scopeKey, body.host, project);
        }
      })();
    },
  });
}

export function useDeleteSnapshot() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  return useMutation({
    mutationFn: ({
      instanceName,
      snapshotName,
      host,
      project,
      reason,
      acknowledgeBillingImpact,
      acknowledgeUpstreamSnapshot,
      confirmSnapshot,
    }: {
      instanceName: string;
      snapshotName: string;
      host: string;
      project?: string;
      reason?: string;
      acknowledgeBillingImpact?: boolean;
      acknowledgeUpstreamSnapshot?: boolean;
      confirmSnapshot?: string;
    }) =>
      api.snapshots.remove(instanceName, snapshotName, host, project, {
        reason,
        acknowledgeBillingImpact,
        acknowledgeUpstreamSnapshot,
        confirmSnapshot,
      }),
    retry: false,
    onSuccess: (result, { instanceName, snapshotName, host, project }) => {
      // important: the row is hidden on the answer, never before it. A refused delete (403, 409,
      // 502) never reaches here and its row stays; one the cluster accepted but has not finished
      // (`settled: false`) stays hidden until the operation's verdict, and comes back if it fails.
      const identity: SnapshotIdentity = {
        actorScope: scopeKey,
        host,
        project: project || "default",
        instance: instanceName,
        name: snapshotName,
      };
      const settled = result.settled !== false;
      const token = markSnapshotDeleted(queryClient, identity, { settled });
      void (async () => {
        // Followed beside the reconcile rather than after it; see useCreateSnapshot.
        const reconciled = reconcileSnapshotState(queryClient, scopeKey);
        if (settled || !result.operation_id) {
          await reconciled;
          return;
        }
        const { verdict, err } = await reconcileSnapshotOperation(
          queryClient, scopeKey, result.operation_id,
          { host, project: identity.project, instance: instanceName },
        );
        await reconciled;
        if (verdict === "failure" || verdict === "partial") {
          clearSnapshotDelete(queryClient, identity, token);
          await reconcileSnapshotState(queryClient, scopeKey);
          toast({
            variant: "destructive",
            title: "Could not delete snapshot",
            description: `The cluster could not delete ${snapshotName}${err ? `: ${err}` : "."}`,
          });
          return;
        }
        settleSnapshotDelete(queryClient, identity);
        if (verdict !== "success") await reconcileSnapshotState(queryClient, scopeKey);
      })();
    },
  });
}

export function useRestoreSnapshot() {
  const queryClient = useQueryClient();
  const { scopeKey } = useActorQueryScope();
  return useMutation({
    mutationFn: ({
      instanceName,
      snapshotName,
      body,
    }: {
      instanceName: string;
      snapshotName: string;
      body: SnapshotRestoreRequest;
    }) => api.snapshots.restore(instanceName, snapshotName, body),
    retry: false,
    onSuccess: (result, { instanceName, body }) => {
      void (async () => {
        // Followed beside the reconcile rather than after it; see useCreateSnapshot.
        const reconciled = reconcileSnapshotState(queryClient, scopeKey);
        if (result.settled !== false || !result.operation_id) {
          await reconciled;
          return;
        }
        await reconcileSnapshotOperation(
          queryClient, scopeKey, result.operation_id,
          { host: body.host, project: body.project || "default", instance: instanceName },
        );
        await reconciled;
      })();
    },
  });
}

// Daemon operation tracking for the snapshot mutations
type CopyOperationInfo = {
  status?: string | null;
  status_code?: number | null;
  err?: string | null;
};

type CopyOperationVerdict = "running" | "success" | "failure" | "partial" | "unknown";

const COPY_OPERATION_POLL_MS = 2_000;
const COPY_OPERATION_MAX_POLL_MS = 30 * 60_000;
const COPY_OPERATION_MAX_TRANSIENT_FAILURES = 4;

function copyOperationVerdict(operation: CopyOperationInfo): CopyOperationVerdict {
  const status = (operation.status ?? "").trim().toLowerCase();
  const statusCode = operation.status_code ?? 0;

  if (status.includes("partial")) return "partial";
  if (statusCode === 200 || ["success", "succeeded", "completed", "done"].includes(status)) {
    return "success";
  }
  if (
    statusCode >= 400 ||
    ["failure", "failed", "cancelled", "canceled", "error", "aborted"].includes(status)
  ) {
    return "failure";
  }
  if (
    (statusCode >= 100 && statusCode < 200) ||
    [
      "created",
      "pending",
      "starting",
      "started",
      "running",
      "cancelling",
      "canceling",
      "stopping",
      "freezing",
      "frozen",
      "thawed",
    ].includes(status)
  ) {
    return "running";
  }
  return "unknown";
}

function waitForCopyPoll(delayMs: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, delayMs));
}

async function reconcileSnapshotState(
  queryClient: QueryClient,
  actorScope: string,
): Promise<void> {
  if (!isAuthActorSynchronized(actorScope)) return;
  await reconcile(queryClient, "snapshot.write").catch(() => undefined);
  if (!isAuthActorSynchronized(actorScope)) return;
  await reconcileInstanceFleet(queryClient, actorScope, { fresh: true }).catch(() => undefined);
}

/**
 * Follow the accepted daemon operation without ever replaying the snapshot mutation, and say how
 * it ended. `unknown` covers a follow that gave up or lost the actor.
 *
 * Read through the snapshot route that answers the operation's initiator, not through
 * `/operations/{id}`, which refuses every caller in a shared cluster's `default` project.
 */
async function reconcileSnapshotOperation(
  queryClient: QueryClient,
  actorScope: string,
  operationId: string,
  target: { host: string; project: string; instance: string },
): Promise<{ verdict: CopyOperationVerdict; err?: string | null }> {
  const startedAt = Date.now();
  let transientFailures = 0;
  let unknownReads = 0;

  while (
    isAuthActorSynchronized(actorScope) &&
    Date.now() - startedAt < COPY_OPERATION_MAX_POLL_MS
  ) {
    try {
      const operation: CopyOperationInfo = await api.snapshots.operation(
        target.instance, operationId, target.host, target.project,
      );
      if (!isAuthActorSynchronized(actorScope)) return { verdict: "unknown" };

      transientFailures = 0;
      const verdict = copyOperationVerdict(operation);
      if (verdict === "success" || verdict === "failure" || verdict === "partial") {
        await reconcileSnapshotState(queryClient, actorScope);
        return { verdict, err: operation.err };
      }
      if (verdict === "unknown") {
        unknownReads += 1;
        if (unknownReads >= COPY_OPERATION_MAX_TRANSIENT_FAILURES) break;
      } else {
        unknownReads = 0;
      }
    } catch (error) {
      if (!isAuthActorSynchronized(actorScope)) return { verdict: "unknown" };
      if (error instanceof APIError && error.status === 429) {
        const remainingMs = Math.max(
          0,
          COPY_OPERATION_MAX_POLL_MS - (Date.now() - startedAt),
        );
        await waitForCopyPoll(Math.min(
          remainingMs,
          Math.max(COPY_OPERATION_POLL_MS, (error.retryAfter ?? 30) * 1_000),
        ));
        continue;
      }
      if (error instanceof APIError && [401, 403, 404].includes(error.status)) break;
      transientFailures += 1;
      if (transientFailures >= COPY_OPERATION_MAX_TRANSIENT_FAILURES) break;
    }

    await waitForCopyPoll(COPY_OPERATION_POLL_MS);
  }

  // Unknown outcomes are read-reconciled once and never cause a second create/delete/restore.
  if (isAuthActorSynchronized(actorScope)) {
    await reconcileSnapshotState(queryClient, actorScope);
  }
  return { verdict: "unknown" };
}
