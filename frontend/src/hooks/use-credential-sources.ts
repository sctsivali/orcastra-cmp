"use client";

import { useQuery } from "@tanstack/react-query";
import { credentialSourcesAPI } from "@/lib/credential-sources-api";
import { retryUnlessUnavailable } from "@/lib/read-error";

/**
 * The App Credentials allow-list (Administrator only; the server answers 403 to anyone else), shared
 * by the Settings section and the capability hint in the key dialogs.
 */
export function useCredentialSources(enabled = true) {
  return useQuery({
    queryKey: ["credential-sources"],
    queryFn: () => credentialSourcesAPI.list(),
    staleTime: 30000,
    retry: retryUnlessUnavailable,
    enabled,
  });
}
