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
): string | null {
  if (integration) {
    const customer = integration.subject_email || integration.subject_external_id || "a customer";
    return `${customer} via ${integration.app_name || integration.api_key_id}`;
  }
  return email || null;
}
