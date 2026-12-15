/**
 * The console page a customer reaches from an integration's link (app/console-launch): no
 * dashboard session, only the one-time token in the link's fragment.
 *
 * The page spends the token once (POST /console-launch/redeem) for a console session, then asks
 * that session for socket tickets before every connect (POST /console-launch/tickets).
 *
 * important: both tokens travel in a JSON body with credentials omitted. The fragment never
 * reaches a server log or a Referer, and the page removes it from the address bar at once. The
 * session is kept for this tab only (sessionStorage), so a reload reconnects while a copied URL
 * opens nothing.
 */

import { APIError } from "@/types/api";
import type { WsTicketRequest, WsTicketResponse } from "@/lib/ws-ticket-api";

export { CONSOLE_LINK_PATH, isConsoleLinkPath } from "@/lib/console-link-path";

/** The token the integration put in the link's fragment: base64url, as the backend mints it. */
const TOKEN_SHAPE = /^[A-Za-z0-9_-]{20,128}$/;
const STORAGE_KEY = "orcastra:console-link";
const REQUEST_TIMEOUT_MS = 20_000;

export interface ConsoleLinkSession {
  session: string;
  /** Unix seconds: the session and every socket opened from it end then. */
  expires_at: number;
  kind: "console" | "terminal";
  console_type: "vga" | "console" | null;
  cluster_id: string;
  project: string;
  instance: string;
  instance_type: string;
}

export const LINK_MESSAGES = {
  noLink: "This page opens from a console link. Open the console again from where you started.",
  linkInvalid: "This console link has already been used or has expired. Open the console again from where you started.",
  sessionEnded: "This console session has ended. Open the console again from where you started.",
  network: "The console service did not answer. Check your connection, then try again.",
} as const;

/** The token from a fragment such as "#abc", or null when it is missing or not token shaped. */
export function tokenFromFragment(hash: string): string | null {
  const raw = hash.startsWith("#") ? hash.slice(1) : hash;
  return TOKEN_SHAPE.test(raw) ? raw : null;
}

function parseRetryAfter(header: string | null): number | undefined {
  if (!header || !/^\d+$/.test(header.trim())) return undefined;
  return Math.max(0, parseInt(header.trim(), 10));
}

async function post<T>(path: string, body: Record<string, string>): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetch(`/api/v1/console-launch/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      credentials: "omit",
      cache: "no-store",
      signal: controller.signal,
    });
  } catch {
    // No status: the recovery backs off and the page offers Try Again.
    throw new Error(LINK_MESSAGES.network);
  } finally {
    clearTimeout(timer);
  }
  if (!response.ok) {
    const payload: unknown = await response.json().catch(() => null);
    const detail = (payload as { detail?: unknown } | null)?.detail;
    const sentence = (detail as { message?: unknown } | null)?.message;
    const message = typeof sentence === "string" ? sentence : `The console service answered ${response.status}.`;
    throw new APIError(message, response.status, detail, parseRetryAfter(response.headers.get("Retry-After")));
  }
  return (await response.json()) as T;
}

/** The code a console-link refusal carries ("link_invalid", "access_ended", ...), if any. */
export function refusalCode(error: unknown): string | null {
  const detail = error instanceof APIError ? error.detail : null;
  const code = (detail as { code?: unknown } | null)?.code;
  return typeof code === "string" ? code : null;
}

// One redeem per token, even when React runs the effect twice: a second POST would find the
// token spent and show "already used" for a link that just worked.
const redeeming = new Map<string, Promise<ConsoleLinkSession>>();

export function redeemConsoleLink(token: string): Promise<ConsoleLinkSession> {
  let pending = redeeming.get(token);
  if (!pending) {
    pending = post<ConsoleLinkSession>("redeem", { token });
    redeeming.set(token, pending);
    // A failed attempt may be tried again (no answer reached the page); a spent one answers 401.
    pending.catch(() => redeeming.delete(token));
  }
  return pending;
}

/**
 * The sentence to end the page with when a ticket refusal is for good, or null when asking again
 * may work (an outage, a busy service, a ticket that was only late).
 */
export function endedFor(error: unknown): string | null {
  const code = refusalCode(error);
  if (code !== "session_ended" && code !== "access_ended") return null;
  return error instanceof Error && error.message ? error.message : LINK_MESSAGES.sessionEnded;
}

/** A minter for lib/socket-source.ts: the request's target is fixed by the session, not by it. */
export function consoleLinkMinter(session: string): (request: WsTicketRequest) => Promise<WsTicketResponse> {
  return () => post<WsTicketResponse>("tickets", { session });
}

function isSession(value: unknown): value is ConsoleLinkSession {
  const v = value as Partial<ConsoleLinkSession> | null;
  return (
    !!v &&
    typeof v.session === "string" &&
    typeof v.expires_at === "number" &&
    (v.kind === "console" || v.kind === "terminal") &&
    typeof v.cluster_id === "string" &&
    typeof v.project === "string" &&
    typeof v.instance === "string"
  );
}

/** This tab's session while it lasts; an ended or unreadable one is removed. */
export function storedSession(nowMs: number = Date.now()): ConsoleLinkSession | null {
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed: unknown = JSON.parse(raw);
    if (isSession(parsed) && parsed.expires_at * 1000 > nowMs) return parsed;
    window.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    /* storage blocked or corrupt: the link has to be opened again */
  }
  return null;
}

export function storeSession(session: ConsoleLinkSession): void {
  try {
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(session));
  } catch {
    /* storage blocked: the console still works until the tab reloads */
  }
}

export function forgetSession(): void {
  try {
    window.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    /* nothing kept */
  }
}
