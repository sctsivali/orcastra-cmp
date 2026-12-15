/**
 * Where an interactive socket (a shell, a serial console, a SPICE display) gets its tickets, and
 * how it recovers when one is refused.
 *
 * The dashboard's own pages need nothing here: tickets come from POST /ws-tickets under the
 * signed-in session, and an ended session signs in again. The console-link page
 * (app/console-launch) has no session; it provides its own source, so the same TerminalView and
 * GraphicsConsole mint from its console session, connect to the console-link sockets and never
 * offer a sign-in.
 */

import { createContext, useContext } from "react";
import type { RecoveryDeps } from "@/lib/socket-recovery";
import type { WsTicketRequest, WsTicketResponse } from "@/lib/ws-ticket-api";

export type TicketMinter = (request: WsTicketRequest) => Promise<WsTicketResponse>;

export interface SocketSource {
  mint: TicketMinter;
  /** Where the ticket is presented, when not the dashboard's own sockets (lib/ws-url.ts). */
  url?: (request: WsTicketRequest, ticket: string) => string;
  /** Replaces the session refresh and the sign-in of lib/socket-recovery.ts. */
  recovery?: Partial<RecoveryDeps>;
}

export const SocketSourceContext = createContext<SocketSource | null>(null);

/** The source an enclosing page provides, or null for the dashboard's own. */
export function useSocketSource(): SocketSource | null {
  return useContext(SocketSourceContext);
}
