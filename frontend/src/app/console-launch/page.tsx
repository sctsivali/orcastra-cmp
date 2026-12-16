"use client";

/**
 * The console page a customer opens from an integration's link (POST
 * /integrations/console-tickets returns it). No dashboard sign-in: the link's fragment carries a
 * one-time token, spent here for a console session that lasts until its end time.
 *
 * A reload keeps the console (this tab's session); a copied address opens nothing, because the
 * token is removed from it before anything else happens.
 */

import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ConsoleLinkNotice } from "@/components/console-link/console-link-notice";
import {
  CONSOLE_LINK_PATH,
  LINK_MESSAGES,
  forgetSession,
  redeemConsoleLink,
  refusalCode,
  storeSession,
  storedSession,
  tokenFromFragment,
  type ConsoleLinkSession,
} from "@/lib/console-link";
import { APIError } from "@/types/api";

const ConsoleLinkView = dynamic(
  () => import("@/components/console-link/console-link-view").then((m) => m.ConsoleLinkView),
  { ssr: false, loading: () => <ConsoleLinkNotice tone="opening" /> },
);

type Phase =
  | { name: "opening" }
  | { name: "refused"; message: string; retry: boolean }
  | { name: "ready"; session: ConsoleLinkSession }
  | { name: "ended"; message: string };

/** What a refused redeem tells the customer, and whether trying again can help. */
function refusal(error: unknown): { message: string; retry: boolean } {
  if (!(error instanceof APIError)) {
    // No answer reached the page: the token may be unspent, so the same link is tried again.
    return { message: error instanceof Error && error.message ? error.message : LINK_MESSAGES.network, retry: true };
  }
  const code = refusalCode(error);
  // A link the server could not read (422) reads like any other dead link.
  if (error.status === 422 || code === "link_invalid") return { message: LINK_MESSAGES.linkInvalid, retry: false };
  // Every other refusal spent the token: a new link is the way back, which its sentence says.
  return { message: error.message || LINK_MESSAGES.linkInvalid, retry: false };
}

export default function ConsoleLinkPage() {
  const router = useRouter();
  const [phase, setPhase] = useState<Phase>({ name: "opening" });
  const [token, setToken] = useState<string | null>(null);

  const open = useCallback((linkToken: string) => {
    setPhase({ name: "opening" });
    redeemConsoleLink(linkToken).then(
      (session) => {
        storeSession(session);
        setPhase({ name: "ready", session });
      },
      (error: unknown) => setPhase({ name: "refused", ...refusal(error) }),
    );
  }, []);

  useEffect(() => {
    const fromLink = tokenFromFragment(window.location.hash);
    // important: off the address bar and out of history before anything else, so a copied URL,
    // a bookmark or a screen share never carries the token. A router write rather than
    // history.replaceState: this effect runs before Next patches history, and the router would
    // otherwise keep the tokened URL and write it back on its next commit.
    if (window.location.hash) router.replace(CONSOLE_LINK_PATH);
    if (fromLink) {
      setToken(fromLink);
      open(fromLink);
      return;
    }
    const kept = storedSession();
    setPhase(kept ? { name: "ready", session: kept } : { name: "refused", message: LINK_MESSAGES.noLink, retry: false });
  }, [open, router]);

  const ended = useCallback((message?: string) => {
    forgetSession();
    setPhase({ name: "ended", message: message ?? LINK_MESSAGES.sessionEnded });
  }, []);

  switch (phase.name) {
    case "opening":
      return <ConsoleLinkNotice tone="opening" />;
    case "refused":
      return (
        <ConsoleLinkNotice
          tone="refused"
          message={phase.message}
          onRetry={phase.retry && token ? () => open(token) : undefined}
        />
      );
    case "ended":
      return <ConsoleLinkNotice tone="ended" message={phase.message} />;
    case "ready":
      return <ConsoleLinkView session={phase.session} onEnded={ended} />;
  }
}
