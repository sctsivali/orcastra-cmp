/**
 * The full-page terminal's tabs: the shell, Files and Credentials, the same views the floating
 * terminal window opens from its title bar. Each mounts on first visit and stays, so a transfer,
 * a half-typed path or a chosen account survives a switch, and the shell keeps its session.
 */

"use client";

import { useCallback, useState } from "react";
import type { GuestPaneTab } from "@/components/console/console-workspace-parts";
import { useCredentialsUnavailableReason } from "@/hooks/use-guest-credentials";
import { useFilesUnavailableReason } from "@/hooks/use-instance-files";
import type { ConsoleConnectionStatus, ConsoleTab } from "@/lib/console-store";
import { currentQuery, replaceQuery } from "@/lib/url-state";

export type TerminalPageTab = Extract<ConsoleTab, "text" | "files" | "credentials">;
export const TERMINAL_PAGE_TABS: readonly TerminalPageTab[] = ["text", "files", "credentials"];

/** The tab a link asks for (`?tab=`), or the shell for anything else. */
export function readTerminalPageTab(value: string | null): TerminalPageTab {
  return value === "files" || value === "credentials" ? value : "text";
}

// A reload keeps the tab: the address bar says which one is in front. A same-path write that
// does not navigate (lib/url-state.ts), so the live shell is never torn down by a tab switch.
function writeTabToUrl(tab: TerminalPageTab): void {
  const params = currentQuery();
  if (tab === "text") params.delete("tab");
  else params.set("tab", tab);
  replaceQuery(window.location.pathname, params);
}

export function useTerminalPageTabs(host: string, project: string, instanceName: string, initial: TerminalPageTab) {
  const filesReason = useFilesUnavailableReason(host, project, instanceName);
  const credentialsReason = useCredentialsUnavailableReason(host, project, instanceName);
  const [chosen, setChosen] = useState<TerminalPageTab>(initial);
  const [visited, setVisited] = useState<ReadonlySet<TerminalPageTab>>(() => new Set<TerminalPageTab>(["text", initial]));
  const [paneStatus, setPaneStatus] = useState<Record<GuestPaneTab, ConsoleConnectionStatus>>({
    files: "connecting",
    credentials: "connecting",
  });

  const reasonFor = (tab: TerminalPageTab): string | undefined =>
    tab === "files" ? filesReason : tab === "credentials" ? credentialsReason : undefined;
  // A tab this person may not open (a shared link, a permission just withdrawn) falls back to the shell.
  const active: TerminalPageTab = reasonFor(chosen) ? "text" : chosen;

  const select = useCallback((next: ConsoleTab) => {
    if (next !== "text" && next !== "files" && next !== "credentials") return;
    setChosen(next);
    setVisited((current) => (current.has(next) ? current : new Set(current).add(next)));
    writeTabToUrl(next);
  }, []);

  const onPaneStatus = useCallback(
    (tab: GuestPaneTab, status: ConsoleConnectionStatus) =>
      setPaneStatus((current) => (current[tab] === status ? current : { ...current, [tab]: status })),
    [],
  );

  return {
    active,
    select,
    visited,
    filesReason,
    credentialsReason,
    paneStatus,
    onPaneStatus,
    /** Whether a tab strip has anything to switch to. */
    hasGuestTabs: !filesReason || !credentialsReason,
  };
}
