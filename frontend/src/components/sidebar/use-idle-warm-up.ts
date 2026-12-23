"use client";

import * as React from "react";
import type { QueryClient } from "@tanstack/react-query";

import { APIError } from "@/types";
import { LIVE_ROUTES, type RouteWarmer } from "./warm-routes";

// The page on screen comes first: nothing is warmed before it has had this long, and then only
// while no read of its own is running.
const SETTLE_MS = 4_000;
const RETRY_MS = 1_500;
const IDLE_TIMEOUT_MS = 2_000;

// A reload empties the browser's copy, not the server's, so warming again only costs the clusters.
const REWARM_MS = 10 * 60_000;
const WARMED_KEY = "orcastra:idle-warm-up";

/** When each menu was last warmed in this tab. Menu paths and times only, no fleet data. */
function readWarmed(): Record<string, number> {
  try {
    const value: unknown = JSON.parse(window.sessionStorage.getItem(WARMED_KEY) ?? "{}");
    return value && typeof value === "object" ? (value as Record<string, number>) : {};
  } catch {
    return {};
  }
}

function writeWarmed(value: Record<string, number>): void {
  try {
    window.sessionStorage.setItem(WARMED_KEY, JSON.stringify(value));
  } catch {
    // Storage is blocked or full: the next reload warms again.
  }
}

function warmedRecently(href: string): boolean {
  const age = Date.now() - Number(readWarmed()[href]);
  return age >= 0 && age < REWARM_MS;
}

/** Too small a connection, or one the person asked to spare, for reads nobody has asked for. */
function connectionIsSpare(): boolean {
  const connection = (navigator as Navigator & {
    connection?: { saveData?: boolean; effectiveType?: string };
  }).connection;
  if (!connection) return true;
  return !connection.saveData && !/2g$/.test(connection.effectiveType ?? "");
}

function whenIdle(callback: () => void): () => void {
  if (typeof window.requestIdleCallback === "function") {
    const id = window.requestIdleCallback(callback, { timeout: IDLE_TIMEOUT_MS });
    return () => window.cancelIdleCallback(id);
  }
  const id = window.setTimeout(callback, 200);
  return () => window.clearTimeout(id);
}

/**
 * Reads the other menus' lists while the browser is idle, so a first visit opens on data.
 *
 * One route at a time, each at most once per account and page load and once in ten minutes per tab,
 * only while the tab is visible and nothing else is loading. A 429 ends it for good: these reads are the first to give way.
 */
export function useIdleWarmUp(
  queryClient: QueryClient,
  actorScope: string,
  enabled: boolean,
  hrefs: readonly string[],
  warmers: Record<string, RouteWarmer>,
  pathname: string,
): void {
  const progress = React.useRef({ actorScope, done: new Set<string>(), stopped: false });
  const latest = React.useRef({ hrefs, warmers });
  latest.current = { hrefs, warmers };

  React.useEffect(() => {
    if (progress.current.actorScope !== actorScope) {
      progress.current = { actorScope, done: new Set(), stopped: false };
      writeWarmed({});
    }
    const run = progress.current;
    if (!enabled || run.stopped || !connectionIsSpare()) return;
    run.done.add(pathname);

    let cancelled = false;
    let timer: number | undefined;
    let cancelIdle: (() => void) | undefined;

    let reading = false;

    const schedule = (delay: number) => {
      window.clearTimeout(timer);
      cancelIdle?.();
      if (cancelled || run.stopped) return;
      timer = window.setTimeout(() => {
        cancelIdle = whenIdle(() => void step());
      }, delay);
    };

    const step = async () => {
      // A tab hidden and shown during a read must not start a second chain beside the first.
      if (cancelled || reading || document.visibilityState !== "visible") return;
      if (queryClient.isFetching() > 0) return schedule(RETRY_MS);
      const href = latest.current.hrefs.find(
        (candidate) =>
          latest.current.warmers[candidate] &&
          !LIVE_ROUTES.has(candidate) &&
          !run.done.has(candidate) &&
          !warmedRecently(candidate),
      );
      if (!href) return;
      run.done.add(href);
      reading = true;
      try {
        await latest.current.warmers[href]();
        writeWarmed({ ...readWarmed(), [href]: Date.now() });
      } catch (error) {
        // Whatever else failed is read again, with its own error state, when its page opens.
        if (error instanceof APIError && error.status === 429) run.stopped = true;
      } finally {
        reading = false;
      }
      schedule(0);
    };

    const onVisibility = () => {
      window.clearTimeout(timer);
      cancelIdle?.();
      if (document.visibilityState === "visible") schedule(SETTLE_MS);
    };

    schedule(SETTLE_MS);
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      cancelIdle?.();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [actorScope, enabled, pathname, queryClient]);
}
