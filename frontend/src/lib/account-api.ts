import { fetchAPI } from "@/lib/api";

/** One sign-in to this dashboard (GET /me/sign-ins). */
export interface AccountSignIn {
  id: string;
  signed_in_at: string;
  method: "identity_provider" | "certificate";
  /** Only when a proxy the deployment trusts named the address. */
  client_ip: string | null;
  user_agent: string | null;
}

export interface AccountSignInHistory {
  items: AccountSignIn[];
  retention_days: number;
}

export const ACCOUNT_SIGN_INS_KEY = ["account-sign-ins"] as const;

export const accountAPI = {
  signIns: (limit: number, signal?: AbortSignal) =>
    fetchAPI<AccountSignInHistory>(`/me/sign-ins?limit=${limit}`, { signal }),
};

/**
 * The sign-in before this session: the newest one that is not this session's own. With no id for
 * this session (its report failed), the newest after the first is the best guess.
 */
export function previousSignIn(items: AccountSignIn[], currentId: string | undefined): AccountSignIn | null {
  if (currentId) return items.find((item) => item.id !== currentId) ?? null;
  return items[1] ?? null;
}
