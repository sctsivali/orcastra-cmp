import { fetchAPI } from "@/lib/api";
import { APIError } from "@/types/api";

/** What a person can be given on a cluster someone else registered. */
export type AccessLevel = "view" | "full";

export type AccessRequestState =
  | "pending" | "delivering" | "waiting" | "failed" | "approved" | "declined" | "expired";

/** The caller's own request, as far as it is theirs to know: never who answered, or why. */
export interface MyAccessRequest {
  id: string;
  /** The id they typed, until they reach the cluster. */
  cluster_id: string;
  /** The id they typed for a server that is registered under another one. */
  asked_as: string | null;
  state: AccessRequestState;
  level: AccessLevel | null;
  match_code: string | null;
  organization_name: string | null;
  next_step: "accept_invitation" | "create_account" | null;
  created_at: string;
  expires_at: string;
  can_ask_again_at: string | null;
}

export interface MyClusterAccess {
  requests: MyAccessRequest[];
  view_only_clusters: string[];
}

/** One party that registered the cluster, and why it cannot give Full Access, if it cannot. */
export interface AccessHolder {
  id: number | null;
  name: string | null;
  synced: boolean;
  full_access_blocked: "no_organization" | "needs_partner" | null;
}

export interface AccessRequestToAnswer {
  id: string;
  cluster_id: string;
  requester_email: string;
  match_code: string;
  state: AccessRequestState;
  level: AccessLevel | null;
  created_at: string;
  expires_at: string;
  organizations: AccessHolder[];
  has_view_only: boolean;
  reason: string | null;
  outcome: string | null;
  roster_push: string | null;
  invitation_expires_at: string | null;
  slow: boolean;
  can_retry: boolean;
}

export interface ClusterViewer {
  id: number;
  cluster_id: string;
  user_email: string;
  granted_by: string;
  created_at: string;
  organization: AccessHolder;
  request_id: string | null;
}

export interface ClusterAccessToAnswer {
  requests: AccessRequestToAnswer[];
  viewers: ClusterViewer[];
}

const requestPath = (id: string, action: string) =>
  `/cluster-access/requests/${encodeURIComponent(id)}/${action}`;

export const clusterAccessAPI = {
  mine: (signal?: AbortSignal) => fetchAPI<MyClusterAccess>("/cluster-access/mine", { signal }),
  toAnswer: (signal?: AbortSignal) =>
    fetchAPI<ClusterAccessToAnswer>("/cluster-access/to-answer", { signal }),
  /** `endpoint` asks for the server behind it, which is registered under an id the caller was not told. */
  ask: ({ clusterId, endpoint }: { clusterId: string; endpoint?: string }) =>
    fetchAPI<MyAccessRequest>("/cluster-access/requests", {
      method: "POST",
      body: JSON.stringify({ cluster_id: clusterId, ...(endpoint ? { endpoint } : {}) }),
    }),
  approve: (id: string, data: { level: AccessLevel; organization_id?: number }) =>
    fetchAPI<ClusterAccessToAnswer>(requestPath(id, "approve"), {
      method: "POST",
      body: JSON.stringify(data),
    }),
  decline: (id: string) =>
    fetchAPI<ClusterAccessToAnswer>(requestPath(id, "decline"), { method: "POST" }),
  retry: (id: string) =>
    fetchAPI<ClusterAccessToAnswer>(requestPath(id, "retry"), { method: "POST" }),
  removeViewer: (viewerId: number) =>
    fetchAPI<void>(`/cluster-access/viewers/${viewerId}`, { method: "DELETE" }),
};

/** The machine-readable half of a structured refusal, when there is one. */
export function refusalOf(error: unknown): { code?: string; retryAt?: string } {
  const detail = error instanceof APIError ? error.detail : undefined;
  if (typeof detail !== "object" || detail === null) return {};
  const { error: code, retry_at: retryAt } = detail as { error?: unknown; retry_at?: unknown };
  return {
    code: typeof code === "string" ? code : undefined,
    retryAt: typeof retryAt === "string" ? retryAt : undefined,
  };
}

// What a member with a lower role gets instead of `cluster_owned_by_another`. The request then
// answers with whom to ask, so both refusals lead to the same card.
const SHARED_CLUSTER = "Not permitted on a cluster shared with another organization";

/** How a registered server and the one just typed were found to be the same. */
export interface SameServer {
  cluster_id: string;
  by: "address" | "certificate";
  /** False when the server never trusted that registration, so nobody has shown it is theirs. */
  trusted: boolean;
}

/** A registration refused because the cluster, or its server, is already registered. */
export type RefusedRegistration =
  /** Someone else registered this id. */
  | { kind: "cluster"; clusterId: string }
  /** The server is registered under an id the caller is not told. `clusterId` is the one they typed. */
  | { kind: "server"; clusterId: string; endpoint: string }
  /** Someone registered the server, but it never trusted them, so nobody is sent to ask them. */
  | { kind: "unconfirmed" }
  /** The server is a cluster the caller already has. */
  | { kind: "held"; clusterId: string }
  /** An Administrator decides whether it is really another server. */
  | { kind: "confirm"; clusterId: string; endpoint: string; sameAs: SameServer[] };

/** What stood in the way of a registration, or null when it failed for any other reason. */
export function refusedRegistration(
  error: unknown, typed: { cluster_id: string; endpoint: string },
): RefusedRegistration | null {
  if (!(error instanceof APIError)) return null;
  const { code } = refusalOf(error);
  if (error.status === 403 && (code === "cluster_owned_by_another" || error.detail === SHARED_CLUSTER)) {
    return { kind: "cluster", clusterId: typed.cluster_id };
  }
  if (code !== "server_already_registered") return null;
  const { cluster_id: known, view_only: viewOnly, same_as: sameAs, unconfirmed } = error.detail as {
    cluster_id?: string; view_only?: boolean; same_as?: SameServer[]; unconfirmed?: boolean;
  };
  if (sameAs?.length) return { kind: "confirm", clusterId: typed.cluster_id, endpoint: typed.endpoint, sameAs };
  if (known) return { kind: viewOnly ? "cluster" : "held", clusterId: known };
  if (unconfirmed) return { kind: "unconfirmed" };
  return { kind: "server", clusterId: typed.cluster_id, endpoint: typed.endpoint };
}

export const VIEW_ONLY_REASON = "You have View Only access to this cluster";
