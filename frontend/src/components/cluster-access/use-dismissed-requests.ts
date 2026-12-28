"use client";

import { useCallback, useMemo, useState } from "react";

const KEY = "orcastra-cluster-access-dismissed";
// Settled requests leave the server's answer after two weeks, so a short list never forgets one
// that would still show.
const KEEP = 50;

function read(): string[] {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(stored) ? stored.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

/** Settled requests this browser was told to stop showing, by id. */
export function useDismissedRequests() {
  // The server render has no storage. It also has no requests to hide, so the two still agree.
  const [ids, setIds] = useState<string[]>(() => (typeof window === "undefined" ? [] : read()));

  const dismiss = useCallback((id: string) => {
    const next = [id, ...read().filter((known) => known !== id)].slice(0, KEEP);
    setIds(next);
    try {
      localStorage.setItem(KEY, JSON.stringify(next));
    } catch {
      // Storage is full or blocked: hidden until the next load.
    }
  }, []);

  return { dismissed: useMemo(() => new Set(ids), [ids]), dismiss };
}
