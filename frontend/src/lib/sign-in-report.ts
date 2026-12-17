/**
 * Records a sign-in in the account's own history (Settings > Account), from the OAuth callback.
 *
 * important: runs inside the callback route handler, the one moment the browser that signed in is
 * the request in hand. The backend keys the row on the token's session, so a repeat adds nothing,
 * and it refuses any token older than a few minutes, so only a fresh sign-in can report.
 */

import { headers } from "next/headers";
import { PROXY_SESSION_HEADER } from "@/lib/api-proxy-auth";
import { FORWARD_CLIENT_IP_HEADERS, trustedForwardedClientIp } from "@/lib/client-ip";
import { INTERNAL_BACKEND_URL } from "@/lib/server/backend-url";

// The sign-in waits for this, so it stays short; a slow backend costs the record, never the sign-in.
const REPORT_DEADLINE_MS = 2_500;

async function browserHeaders(forward: Headers): Promise<void> {
  try {
    const inbound = await headers();
    const agent = inbound.get("user-agent");
    if (agent) forward.set("user-agent", agent);
    // The same rule as the /api/v1 proxy: an address only from an edge the deployment trusts.
    if (FORWARD_CLIENT_IP_HEADERS) {
      const client = trustedForwardedClientIp(inbound);
      if (client) {
        forward.set("x-orcastra-client-ip", client.ip);
        forward.set("x-orcastra-client-ip-source", client.source);
      }
    }
  } catch {
    // Outside a request scope there is no browser to describe; the row is kept without it.
  }
}

/** The recorded sign-in's id, or undefined when it could not be recorded. Never throws. */
export async function reportSignIn(accessToken: string | undefined): Promise<string | undefined> {
  if (!accessToken) return undefined;
  try {
    const forward = new Headers({ authorization: `Bearer ${accessToken}`, accept: "application/json" });
    // important: the session mark puts the report in this token's own rate-limit bucket. Unmarked,
    // it would share the frontend container's address bucket (or, behind a trusted proxy, the
    // browser's), which anyone can spend with anonymous calls to keep a sign-in off the record.
    forward.set(PROXY_SESSION_HEADER, "session");
    await browserHeaders(forward);
    const response = await fetch(`${INTERNAL_BACKEND_URL}/api/v1/me/sign-ins`, {
      method: "POST",
      headers: forward,
      cache: "no-store",
      signal: AbortSignal.timeout(REPORT_DEADLINE_MS),
    });
    // 403: an account with no role yet; its sign-ins are recorded once it is given one.
    if (response.status === 403) return undefined;
    if (!response.ok) {
      console.warn(`[auth] sign-in not recorded: the backend answered ${response.status}`);
      return undefined;
    }
    const body = (await response.json()) as { id?: unknown };
    return typeof body.id === "string" ? body.id : undefined;
  } catch (error) {
    console.warn(`[auth] sign-in not recorded: ${error instanceof Error ? error.name : "request failed"}`);
    return undefined;
  }
}
