/** Settings > Orcastra Flow: the official Orcastra add-on (SSO, logs, a public address). */

import { fetchAPI } from "@/lib/api";

export interface FlowStatus {
  connected: boolean;
  flow_url: string;
  slug: string | null;
  public_url: string | null;
  connected_at: number | null;
  connected_by: string | null;
  tunnel: "up" | "down" | "connecting" | "unknown";
  agent_seen_at: number | null;
  pending: boolean;
}

export const flowApi = {
  status: () => fetchAPI<FlowStatus>("/orcastra-flow"),
  connect: (instanceName: string) =>
    fetchAPI<{ authorize_url: string }>("/orcastra-flow/connect", {
      method: "POST",
      body: JSON.stringify({ instance_name: instanceName }),
    }),
  complete: (code: string, state: string) =>
    fetchAPI<FlowStatus>("/orcastra-flow/connect/complete", { method: "POST", body: JSON.stringify({ code, state }) }),
  disconnect: () => fetchAPI<FlowStatus>("/orcastra-flow/disconnect", { method: "POST" }),
};
