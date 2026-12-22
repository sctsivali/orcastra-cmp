/**
 * How a console session's protocol is spelled. Sibling of `integration-display.ts`: the Sessions
 * tables, their filter menus, the session detail and the console's resource bar all name the same
 * session, so they read one word from here rather than each inventing theirs.
 */

import { formatLabel } from "@/lib/utils";

/** The stored protocol of a VM's display session. A value in the audit trail, never shown. */
export const GRAPHICS_SESSION_PROTOCOL = "spice-graphics";

// important: a lookup with a formatLabel fallback, so an unknown protocol is never labelled a
// human terminal session. An agent driving a desktop through the MCP surface is neither, and
// calling it a terminal would attribute machine activity to a person.
//
// The label names what the operator gets rather than the wire protocol. The stored value keeps
// its spelling so existing audit rows map without a migration.
const SESSION_PROTOCOL_LABELS: Record<string, string> = {
  [GRAPHICS_SESSION_PROTOCOL]: "Graphical Console",
  "websocket-terminal": "Terminal",
  "mcp-desktop": "Agent (desktop)",
};

export function sessionProtocolLabel(protocol: string | null | undefined): string {
  return SESSION_PROTOCOL_LABELS[protocol ?? ""] ?? formatLabel(protocol ?? "unknown");
}

/** A session an integration key opened from a console link: the key, and the customer it named. */
export interface SessionIntegration {
  api_key_id: string;
  /** Live sessions only; the audit row keeps the key id. */
  app_name?: string | null;
  subject_external_id: string | null;
  subject_email: string | null;
}

/**
 * Who a session row names: the person, or for a console link the integration's customer and the
 * key that opened it. Never a made-up person: a key's session has no user.
 */
export function sessionActor(
  email: string | null | undefined,
  integration: SessionIntegration | null | undefined,
  /** What a Tenant reads instead of somebody else's identity, ex; "Your provider". */
  label?: string | null,
): string | null {
  if (label) return label;
  if (integration) {
    const customer = integration.subject_email || integration.subject_external_id || "a customer";
    return `${customer} via ${integration.app_name || integration.api_key_id}`;
  }
  return email || null;
}

// Why a session ended, from its disconnect row (session_audit_logs.end_reason). The server's close
// tokens come from backend/app/core/ws_close.py; the rest say which side of the relay went away.
const SESSION_END_LABELS: Record<string, string> = {
  client_closed: "Closed by the viewer",
  upstream_closed: "Ended on the instance",
  upstream_lost: "Lost the cluster connection",
  setup_failed: "Did not start",
  terminated: "Terminated by an operator",
  powered_down: "Instance shut down",
  taken_over: "Another viewer took over",
  session_ended: "Sign-in session ended",
  reauthorize_failed: "Access could not be rechecked",
  break_glass_expired: "Break-glass grant expired",
  migration_fenced: "Instance is migrating",
  "access_revoked:account_ended": "Access revoked: account ended",
  "access_revoked:role_changed": "Access revoked: role changed",
  "access_revoked:access_ended": "Access revoked",
  "access_revoked:instance_replaced": "Access revoked: instance replaced",
};

/** Why a session ended, or null for a row that does not say (a connect row, or one from before 052). */
export function sessionEndLabel(reason: string | null | undefined): string | null {
  if (!reason) return null;
  return SESSION_END_LABELS[reason] ?? formatLabel(reason.replace(/[:_]+/g, " "));
}
