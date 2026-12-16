"use client";

/**
 * One console session from an integration's link: the instance's shell, serial console or
 * display, and nothing else of the dashboard (no files, power, credentials or other instances).
 *
 * The sockets mint their tickets from the link's session (lib/socket-source.ts), so the same
 * TerminalView and GraphicsConsole as the dashboard run here without a sign-in. The session ends
 * at a fixed time; the page says when, and the server closes the socket then too.
 *
 * Client only (the page loads it with ssr: false): xterm and the SPICE client need a browser.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Keyboard, Monitor, Terminal as TerminalIcon } from "lucide-react";
import { BUILT_IN_NAME } from "@/components/branding/auth-brand-mark";
import { usePublicBranding } from "@/components/branding/public-branding-context";
import { SessionStatusBadge, type SessionStatus } from "@/components/terminal/session-status";
import { TerminalView, type TerminalViewHandle } from "@/components/terminal/terminal-view";
import { GraphicsConsole, type GraphicsConsoleHandle } from "@/components/console/graphics-console";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { OverflowText } from "@/components/ui/overflow-text";
import { toast } from "@/hooks/use-toast";
import { LINK_MESSAGES, consoleLinkMinter, endedFor, type ConsoleLinkSession } from "@/lib/console-link";
import { SocketSourceContext, type SocketSource } from "@/lib/socket-source";
import { consoleLinkSocketUrl } from "@/lib/ws-url";
import type { KeyCombo } from "@/lib/spice/keys";
import { cn, formatClockTime } from "@/lib/utils";

// Below this, the end time turns into a countdown in the caution tone.
const ENDING_SOON_S = 10 * 60;
const CLOCK_TICK_MS = 15_000;
const CTRL_ALT_DEL: Pick<KeyCombo, "keys"> = { keys: ["ctrl", "alt", "delete"] };

function endsLabel(expiresAt: number, nowMs: number): { text: string; soon: boolean } {
  const left = Math.max(0, Math.round(expiresAt - nowMs / 1000));
  if (left <= ENDING_SOON_S) {
    const minutes = Math.max(1, Math.ceil(left / 60));
    return { text: `Session ends in ${minutes}m`, soon: true };
  }
  return { text: `Session ends at ${formatClockTime(expiresAt * 1000)}`, soon: false };
}

/** A terminal's or a display's state in the four words of the status badge. */
function badgeStatus(status: string): SessionStatus {
  if (status === "connected") return "connected";
  if (status === "ended") return "disconnected";
  if (status === "error") return "error";
  return "connecting";
}

function kindLabel(session: ConsoleLinkSession): string {
  if (session.kind === "terminal") return "Terminal";
  return session.console_type === "vga" ? "Display" : "Serial Console";
}

export function ConsoleLinkView({
  session,
  onEnded,
}: {
  session: ConsoleLinkSession;
  /** The session is over: its time is up, or the server ended it (`message`, in its words). */
  onEnded: (message?: string) => void;
}) {
  const branding = usePublicBranding();
  const name = branding?.app_name ?? BUILT_IN_NAME;
  const graphical = session.kind === "console" && session.console_type === "vga";
  const [status, setStatus] = useState<SessionStatus>("connecting");
  const [now, setNow] = useState(() => Date.now());
  const [confirmKeys, setConfirmKeys] = useState(false);
  const terminalRef = useRef<TerminalViewHandle | null>(null);
  const graphicsRef = useRef<GraphicsConsoleHandle | null>(null);
  const onEndedRef = useRef(onEnded);
  onEndedRef.current = onEnded;

  const source = useMemo<SocketSource>(() => {
    const mint = consoleLinkMinter(session.session);
    let over = false;
    return {
      // The console-link sockets: the URL carries the ticket alone (lib/ws-url.ts).
      url: consoleLinkSocketUrl,
      // A ticket refused for good (the server ended the session, or the key lost it) ends the
      // page: asking again cannot work, so no Reconnect is left on screen to suggest it might.
      mint: async (request) => {
        try {
          return await mint(request);
        } catch (error) {
          const ended = endedFor(error);
          if (ended !== null) {
            over = true;
            onEndedRef.current(ended);
          }
          throw error;
        }
      },
      recovery: {
        // No sign-in behind this page: a refused ticket means the session is over once its time
        // is up or the server said so; otherwise one more ticket settles it (a spent or late one).
        refresh: async () => (!over && Date.now() < session.expires_at * 1000 ? "unchanged" : "revoked"),
        reauthenticate: () => false,
        sessionEndedMessage: LINK_MESSAGES.sessionEnded,
      },
    };
  }, [session.session, session.expires_at]);

  useEffect(() => {
    document.title = `${session.instance} ${kindLabel(session).toLowerCase()}`;
  }, [session]);

  // The end of the session, on the page's clock; the server closes the socket on its own.
  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), CLOCK_TICK_MS);
    const end = window.setTimeout(() => onEndedRef.current(), Math.max(0, session.expires_at * 1000 - Date.now()));
    return () => {
      window.clearInterval(tick);
      window.clearTimeout(end);
    };
  }, [session.expires_at]);

  // A connected shell or display would be lost with the tab, so the browser asks first. A reload
  // asks too; it reconnects from this tab's session.
  useEffect(() => {
    if (status !== "connected") return;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => window.removeEventListener("beforeunload", onBeforeUnload);
  }, [status]);

  const sendCtrlAltDel = useCallback(async () => {
    const sent = await graphicsRef.current?.sendCombo(CTRL_ALT_DEL);
    toast(sent ? { title: "Ctrl+Alt+Del sent" } : { title: "Could not send keys", description: "The console is not connected yet.", variant: "destructive" });
    graphicsRef.current?.focus();
  }, []);

  const ends = endsLabel(session.expires_at, now);
  const Icon = graphical ? Monitor : TerminalIcon;

  return (
    <SocketSourceContext.Provider value={source}>
      <div className="flex h-[100dvh] flex-col bg-background">
        <header className="flex min-h-12 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b bg-muted/50 px-3 py-1.5">
          <Icon className="h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
          <h1 className="min-w-0 font-medium" translate="no">
            <OverflowText value={session.instance} label="server name" />
          </h1>
          <span className="shrink-0 text-sm text-muted-foreground">{kindLabel(session)}</span>
          <SessionStatusBadge status={status} chrome={false} />
          <span
            className={cn("shrink-0 text-xs tabular-nums", ends.soon ? "font-medium text-status-pending" : "text-muted-foreground")}
            role={ends.soon ? "status" : undefined}
            aria-live={ends.soon ? "polite" : undefined}
          >
            {ends.text}
          </span>
          <div className="ml-auto flex items-center gap-2">
            {graphical && (
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-8 gap-1.5 px-2 touch-manipulation"
                disabled={status !== "connected"}
                onClick={() => setConfirmKeys(true)}
              >
                <Keyboard className="h-4 w-4" aria-hidden="true" />
                <span className="text-xs">Ctrl+Alt+Del</span>
              </Button>
            )}
            <span className="hidden text-xs text-muted-foreground sm:inline" translate="no">{name}</span>
          </div>
        </header>

        <main className="min-h-0 flex-1">
          {graphical ? (
            <GraphicsConsole
              ref={graphicsRef}
              consoleId="console-link"
              instanceName={session.instance}
              // Unused here: the ticket names the target, so the page never holds it.
              host=""
              project=""
              onStatus={(next) => setStatus(badgeStatus(next))}
            />
          ) : (
            <TerminalView
              ref={terminalRef}
              kind={session.kind === "terminal" ? "shell" : "serial"}
              instanceName={session.instance}
              host=""
              project=""
              onStatus={(next) => setStatus(badgeStatus(next))}
              onReady={() => terminalRef.current?.focus()}
            />
          )}
        </main>
      </div>

      <AlertDialog open={confirmKeys} onOpenChange={setConfirmKeys}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Send Ctrl+Alt+Del?</AlertDialogTitle>
            <AlertDialogDescription>
              On Windows this opens the sign-in or security screen. On many Linux servers it restarts the server.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={() => void sendCtrlAltDel()}>Send Ctrl+Alt+Del</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </SocketSourceContext.Provider>
  );
}
