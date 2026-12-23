"use client";

import { useState, type ReactNode } from "react";
import { Loader2, Unlock, RefreshCw, ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { TableLink } from "@/components/ui/table-link";
import { UnsealVaultDialog, preloadUnsealVaultDialog } from "@/components/lazy-dialogs";
import { useOpenedOnce } from "@/hooks/use-deferred-dialog";
import { usePermissions } from "@/hooks/use-permissions";
import { useVaultStatus } from "@/hooks/use-vault-status";

// A sealed Vault makes the dashboard look like a deployment with no clusters. This says what is
// wrong, on every page, and clears on its own when Vault answers again. It is a notice rather
// than a lock: whatever still works keeps working, and nothing is hidden from an operator.

type NoticeCopy = { title: string; body: ReactNode };

const ADMIN_COPY: Record<NonNullable<ReturnType<typeof useVaultStatus>["state"]>, NoticeCopy> = {
  sealed: {
    title: "Vault is sealed",
    body: (
      <>
        Cluster credentials are locked, so cluster data cannot be read and lists may be empty or out
        of date. Unseal it here with the key shares, or run{" "}
        <span className="font-mono text-foreground">vault operator unseal</span> on the Vault host up to its key
        threshold.
      </>
    ),
  },
  uninitialized: {
    title: "Vault is not initialized",
    body: "Initialize and unseal Vault before cluster data can be read.",
  },
  unreachable: {
    title: "Vault is unreachable",
    body: "The backend cannot reach Vault, so cluster data cannot be read and lists may be empty or out of date.",
  },
  token_refused: {
    title: "Vault rejects the dashboard's token",
    body: (
      <>
        The token in <span className="font-mono text-foreground">VAULT_TOKEN</span> expired or was revoked, so
        cluster data, certificates and API keys cannot be read. Create a periodic token on the Vault host, put it in{" "}
        <span className="font-mono text-foreground">VAULT_TOKEN</span> and recreate the backend container; the
        dashboard renews it from then on.
      </>
    ),
  },
  unavailable: {
    title: "Cluster registry unreadable",
    body: "Vault answered, but the cluster registry could not be read. Check that the backend token may list the clusters path.",
  },
};

const OPERATOR_COPY: NoticeCopy = {
  title: "Secret store unavailable",
  body: "Cluster data may be missing or out of date. Contact your administrator.",
};

// A state this build does not know yet (a newer backend) still shows a notice, never a crash.
const UNKNOWN_ADMIN_COPY: NoticeCopy = {
  title: "Secret store unavailable",
  body: "Vault cannot serve the dashboard right now, so cluster data may be missing or out of date.",
};

export function VaultNotice() {
  const { state, status, checking, checkNow } = useVaultStatus();
  const { isAdmin } = usePermissions();
  const [unsealOpen, setUnsealOpen] = useState(false);
  const unsealMounted = useOpenedOnce(unsealOpen);
  if (!state) return null;

  const { title, body } = isAdmin ? (ADMIN_COPY[state] ?? UNKNOWN_ADMIN_COPY) : OPERATOR_COPY;
  const reason = isAdmin ? status?.detail?.reason ?? status?.detail?.registry_error : null;

  return (
    <div className="border-b border-warning/40 bg-warning/10">
      <div
        role="status"
        aria-live="polite"
        className="container flex flex-col gap-3 px-4 py-3 text-sm sm:flex-row sm:items-start sm:justify-between md:px-6 lg:px-8"
      >
        <div className="flex min-w-0 gap-3">
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
          <div className="min-w-0 space-y-1">
            <p className="font-medium text-foreground">{title}</p>
            <p className="text-muted-foreground">
              {body}
              {status?.registry_source === "last_known" ? " Showing the last known cluster list." : ""}{" "}
              This notice clears on its own when Vault recovers.
            </p>
            {reason && <p className="font-mono text-xs text-muted-foreground break-all">{reason}</p>}
            {isAdmin && (
              <p className="text-muted-foreground">
                <TableLink href="/inventory/warnings/host-health">Host Health</TableLink> shows every service the
                dashboard depends on.
              </p>
            )}
          </div>
        </div>
        <div className="flex shrink-0 flex-wrap gap-2 self-start">
          {isAdmin && state === "sealed" && (
            <Button
              size="sm"
              onPointerEnter={() => void preloadUnsealVaultDialog().catch(() => undefined)}
              onFocus={() => void preloadUnsealVaultDialog().catch(() => undefined)}
              onClick={() => setUnsealOpen(true)}
            >
              <Unlock className="mr-2 h-4 w-4" aria-hidden="true" />
              Unseal Vault
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={checkNow} disabled={checking}>
            {checking ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <RefreshCw className="mr-2 h-4 w-4" />}
            Check now
          </Button>
        </div>
      </div>
      {isAdmin && unsealMounted && <UnsealVaultDialog open={unsealOpen} onOpenChange={setUnsealOpen} />}
    </div>
  );
}
