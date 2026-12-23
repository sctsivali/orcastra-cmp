"use client";

/** The console-link page when no console is on screen: opening it, refused, or ended. */

import { AlertCircle, Clock, RotateCcw } from "lucide-react";
import { AuthBrandMark, BUILT_IN_NAME, useAuthFooterText } from "@/components/branding/auth-brand-mark";
import { usePublicBranding } from "@/components/branding/public-branding-context";
import { IllustrationFallback } from "@/components/illustrations/illustration-frame";
import { LoadingLottie } from "@/components/loading-lottie";
import { Button } from "@/components/ui/button";
import { AccessGateIllustration, DisconnectedIllustration } from "@/components/illustrations/scenes/states";

export type ConsoleLinkNoticeTone = "opening" | "refused" | "ended";

export function ConsoleLinkNotice({
  tone,
  message,
  onRetry,
}: {
  tone: ConsoleLinkNoticeTone;
  message?: string;
  /** Offered only where trying again can work (no answer reached the page). */
  onRetry?: () => void;
}) {
  const branding = usePublicBranding();
  const footer = useAuthFooterText();
  const name = branding?.app_name ?? BUILT_IN_NAME;
  const Scene = tone === "ended" ? DisconnectedIllustration : AccessGateIllustration;
  return (
    <main className="flex min-h-[100dvh] flex-col items-center justify-center gap-6 bg-background px-6 py-10 text-center">
      <AuthBrandMark withoutLogo="nothing" />
      <div className="w-full max-w-md space-y-4 rounded-lg border bg-card p-6 shadow-sm" role={tone === "opening" ? "status" : "alert"} aria-live="polite">
        {tone === "opening" ? (
          <>
            <LoadingLottie size={56} className="mx-auto" />
            <h1 className="text-base font-semibold text-balance">Opening Console…</h1>
          </>
        ) : (
          <>
            <Scene size="md" className="mx-auto" />
            <IllustrationFallback>
              {tone === "ended" ? (
                <Clock className="mx-auto h-8 w-8 text-muted-foreground" aria-hidden="true" />
              ) : (
                <AlertCircle className="mx-auto h-8 w-8 text-status-offline" aria-hidden="true" />
              )}
            </IllustrationFallback>
            <h1 className="text-base font-semibold text-balance">
              {tone === "ended" ? "Console Session Ended" : "Console Not Available"}
            </h1>
            {message && <p className="text-sm text-muted-foreground text-pretty">{message}</p>}
            {onRetry && (
              <Button type="button" variant="outline" size="sm" onClick={onRetry}>
                <RotateCcw className="mr-2 h-4 w-4" aria-hidden="true" />
                Try Again
              </Button>
            )}
          </>
        )}
      </div>
      <p className="text-xs text-muted-foreground" translate="no">{footer ?? name}</p>
    </main>
  );
}
