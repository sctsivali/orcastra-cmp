import { fetchAPI } from "@/lib/api";
import { APIError } from "@/types/api";

/** What a person can be given on a cluster someone else registered. */
export type AccessLevel = "view" | "full";

export type AccessRequestState =
  | "pending" | "delivering" | "waiting" | "failed" | "approved" | "declined" | "expired";

/** The caller's own request, as far as it is theirs to know: never who answered, or why. */
export interface MyAccessRequest {
  id: string;
  cluster_id: string;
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
  ask: (clusterId: string) =>
    fetchAPI<MyAccessRequest>("/cluster-access/requests", {
      method: "POST",
      body: JSON.stringify({ cluster_id: clusterId }),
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

/** Whether registering was refused because the cluster is already registered by someone else. */
export function isAlreadyRegistered(error: unknown): boolean {
  if (!(error instanceof APIError) || error.status !== 403) return false;
  return refusalOf(error).code === "cluster_owned_by_another" || error.detail === SHARED_CLUSTER;
}

export const VIEW_ONLY_REASON = "You have View Only access to this cluster";
