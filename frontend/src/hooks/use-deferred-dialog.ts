"use client";

import * as React from "react";

/**
 * True from the first time `open` is true. A dialog loaded on demand is mounted then and stays
 * mounted, so its closing animation and focus return work as they would without the split.
 */
export function useOpenedOnce(open: boolean): boolean {
  const opened = React.useRef(false);
  if (open) opened.current = true;
  return opened.current;
}

/** Fetch code a page will probably need once the browser is idle, so the click does not wait. */
export function usePreloadWhenIdle(load: () => Promise<unknown>): void {
  const loadRef = React.useRef(load);
  React.useEffect(() => {
    // A failed preload is silent: opening the dialog asks for the chunk again.
    const run = () => void loadRef.current().catch(() => undefined);
    if (typeof window.requestIdleCallback === "function") {
      const id = window.requestIdleCallback(run, { timeout: 3_000 });
      return () => window.cancelIdleCallback(id);
    }
    const id = window.setTimeout(run, 1_000);
    return () => window.clearTimeout(id);
  }, []);
}
