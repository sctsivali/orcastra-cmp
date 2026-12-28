/**
 * WebSocket URLs: one table for every socket this app opens.
 *
 * important: a socket proves who opened it with a single-use ticket minted right before it
 * connects (lib/ws-ticket-api.ts), never with the access token. A browser cannot set headers on
 * an upgrade, and a URL is what proxies, access logs and crash reports keep.
 *
 * NEXT_PUBLIC_API_URL gives the backend host, so sockets reach the same reverse proxy or tunnel
 * as HTTP calls; the Next proxy does not carry upgrades.
 */

import { CONSOLE_LINK_SOCKETS } from "@/lib/edition";
import type { SocketSource } from "@/lib/socket-source";
import { mintWsTicket, type WsTicketRequest } from "@/lib/ws-ticket-api";
import { SOCKET_MESSAGES } from "@/lib/ws-close";

export type { WsTicketRequest } from "@/lib/ws-ticket-api";

// The close codes and what they mean live in lib/ws-close.ts, which the contract check compiles
// on its own.
export { WS_CLOSE } from "@/lib/ws-close";

/**
 * A console that was on screen keeps trying for this long after its instance powered down or its
 * connection dropped: a restart passes through Stopped, so "not running" (4404) inside the window
 * means "not yet". Outside it, or before the first connect, 4404 stays final.
 */
export const INSTANCE_RETURN_WINDOW_MS = 180_000;
export const INSTANCE_RETURN_POLL_MS = 3_000;
export const WAITING_FOR_INSTANCE = "The instance is not running. The console reconnects when it starts again.";

/**
 * Retries count again from the first only once a session has stayed up this long. A session that
 * dies sooner keeps the backoff going, otherwise two viewers trade a display, or a shell that
 * cannot stay open is retried every second, for as long as the page is open.
 */
export const STABLE_SESSION_MS = 10_000;

export const ACCESS_REVOKED_MESSAGE = SOCKET_MESSAGES.accessRevoked;

/**
 * Derive WebSocket protocol + host from NEXT_PUBLIC_API_URL.
 *
 *   "https://api.example.com"   -> { protocol: "wss:", host: "api.example.com" }
 *   "http://192.168.1.5:4050"   -> { protocol: "ws:",  host: "192.168.1.5:4050" }
 *   (unset / "")                -> { protocol: "ws:",  host: "<page host>:4050" }
 */
function getWsBase(): { protocol: string; host: string } {
  const apiUrl = process.env.NEXT_PUBLIC_API_URL || "";
  if (apiUrl) {
    const protocol = apiUrl.startsWith("https://") ? "wss:" : "ws:";
    const host = apiUrl.replace(/^https?:\/\//, "").replace(/\/+$/, "");
    return { protocol, host };
  }
  const isHttps = typeof window !== "undefined" && window.location.protocol === "https:";
  const hostname = typeof window !== "undefined" ? window.location.hostname : "localhost";
  return { protocol: isHttps ? "wss:" : "ws:", host: `${hostname}:4050` };
}

function socketPath(request: WsTicketRequest): string {
  const enc = encodeURIComponent;
  switch (request.kind) {
    case "monitoring":
      return "/api/v1/monitoring/ws";
    case "tasks":
      return "/api/v1/tasks/ws";
    case "events":
      return `/api/v1/events/ws?host=${enc(request.host)}`;
    case "terminal":
      return (
        `/api/v1/terminal/ws/${enc(request.instance)}` +
        `?host=${enc(request.host)}&project=${enc(request.project)}`
      );
    case "console":
      return (
        `/api/v1/console/${enc(request.instance)}/ws` +
        `?host=${enc(request.host)}&project=${enc(request.project)}&console_type=${request.console_type}`
      );
  }
}

function withTicket(request: WsTicketRequest, ticket: string): string {
  const { protocol, host } = getWsBase();
  const path = socketPath(request);
  return `${protocol}//${host}${path}${path.includes("?") ? "&" : "?"}ticket=${encodeURIComponent(ticket)}`;
}

/**
 * A console-link socket's URL (lib/socket-source.ts): the ticket and nothing else. The backend takes
 * the instance, cluster and project from the ticket it signed, so a customer's page never holds
 * where its instance lives.
 */
export function consoleLinkSocketUrl(request: WsTicketRequest, ticket: string): string {
  const { protocol, host } = CONSOLE_LINK_SOCKETS === "page"
    ? { protocol: window.location.protocol === "https:" ? "wss:" : "ws:", host: window.location.host }
    : getWsBase();
  const socket = request.kind === "terminal" ? "terminal" : "console";
  return `${protocol}//${host}/api/v1/console-launch/ws/${socket}?ticket=${encodeURIComponent(ticket)}`;
}

/**
 * A socket URL carrying a freshly minted ticket. A failed mint rejects with the APIError.
 * Without a `source` the ticket comes from the dashboard's POST /ws-tickets and opens the
 * dashboard's own sockets; a page without a sign-in supplies its own (lib/socket-source.ts).
 */
export async function ticketedSocketUrl(request: WsTicketRequest, source?: SocketSource | null): Promise<string> {
  const mint = source?.mint ?? mintWsTicket;
  const { ticket } = await mint(request);
  return (source?.url ?? withTicket)(request, ticket);
}

/** A SPICE session's URLs: the main channel's, then one per further channel (display, inputs, cursor). */
export async function spiceSocketUrls(
  instance: string,
  host: string,
  project: string,
  source?: SocketSource | null,
): Promise<{ main: string; channels: string[] }> {
  const request: WsTicketRequest = { kind: "console", host, project, instance, console_type: "vga" };
  const url = source?.url ?? withTicket;
  const mint = source?.mint ?? mintWsTicket;
  const { ticket, tickets } = await mint(request);
  const all = tickets && tickets.length > 0 ? tickets : [ticket];
  return { main: url(request, all[0]), channels: all.slice(1).map((t) => url(request, t)) };
}
