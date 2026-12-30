"use client";

import { useRef, useState, type RefObject } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { DestructiveConfirmDialog } from "@/components/ui/destructive-confirm-dialog";
import { toast } from "@/hooks/use-toast";
import { api } from "@/lib/api";
import { anOwnerKeyWorks } from "@/lib/key-ownership-display";
import { reconcileMutationImpact } from "@/lib/mutation-coherence";
import { plural } from "@/lib/utils";
import type { IntegrationOrganization } from "@/types/api";

interface EndPurchaseDialogProps {
  organization: Pick<IntegrationOrganization, "id" | "name" | "owner_key_state" | "owner_keys">;
  /** The cluster whose purchase ends, or null while the dialog is closed. */
  clusterId: string | null;
  onClose: () => void;
  /** Takes focus once the purchase ended, because its End Purchase button is gone then. */
  fallbackFocus: RefObject<HTMLElement | null>;
}

/**
 * End a purchase OrcaHub never ended, for an administrator. The usual cause is an owner key that is
 * gone, so the revoke can no longer arrive: the buyer keeps its access and everybody else on the
 * cluster stays limited. Only access is removed, and selling to the organization again restores it.
 */
export function EndPurchaseDialog({ organization, clusterId, onClose, fallbackFocus }: EndPurchaseDialogProps) {
  const queryClient = useQueryClient();
  const orgId = String(organization.id);
  const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(false);
  // Held through the closing fade, so the text does not blank while the dialog leaves.
  const shown = useRef(clusterId ?? "");
  if (clusterId) shown.current = clusterId;
  const cluster = shown.current;

  const preview = useQuery({
    // Outside the "organizations" family, which ending the purchase reads again: this one would run
    // once more for a purchase that is already gone.
    queryKey: ["purchase-end", orgId, cluster],
    queryFn: () => api.organizations.previewPurchaseEnd(orgId, cluster),
    enabled: Boolean(clusterId),
    staleTime: 0,
    gcTime: 0,
  });
  const end = useMutation({
    mutationFn: (reason: string) => api.organizations.endPurchase(orgId, cluster, reason),
    onSuccess: async () => {
      await reconcileMutationImpact(queryClient, "organization.write").catch(() => undefined);
      toast({ title: "Purchase ended", description: `${organization.name} no longer has access on ${cluster}.` });
      onClose();
    },
    onError: (failure: Error) => setError(failure.message),
  });

  const confirm = async (reason?: string) => {
    if (inFlight.current || !reason) return;
    inFlight.current = true;
    setError(null);
    try {
      await end.mutateAsync(reason);
    } catch {
      // The error sits above the buttons.
    } finally {
      inFlight.current = false;
    }
  };

  const answer = preview.data;
  const freed = answer?.organizations_freed ?? [];
  const alreadyEnded = answer?.phase === "ended";
  const syncs = anOwnerKeyWorks(organization);

  return (
    <DestructiveConfirmDialog
      open={Boolean(clusterId)}
      onOpenChange={(open) => {
        if (open) return;
        setError(null);
        onClose();
      }}
      title="End Purchase"
      description={
        <>
          {organization.name} loses the access it bought on {cluster}. Instances, projects, and data stay.
          {freed.length > 0 && ` The limits it puts on ${freed.join(", ")} here are lifted.`}
          {answer && !alreadyEnded && answer.people.length === 0 && " Nobody has access through it now."}
          {syncs && " Its owner key still works, so cancel the sale in OrcaHub first, or OrcaHub may restore it."}
          {!syncs && organization.owner_key_state === "unknown" &&
            " Its owner key could not be checked. If it still works, OrcaHub may restore the sale."}
        </>
      }
      dependents={
        answer && answer.people.length > 0
          ? { summary: `${plural(answer.people.length, "person loses", "people lose")} access`, names: answer.people }
          : undefined
      }
      confirmLabel="End Purchase"
      pendingLabel="Ending…"
      pending={end.isPending}
      // A preview kept from an earlier look may name people who have changed since.
      preparing={!answer || preview.isFetching || alreadyEnded}
      preparingLabel={clusterId && preview.isFetching ? "Checking who loses access…" : undefined}
      confirmPhrase={{ prompt: "Type the cluster name to confirm", value: cluster }}
      reasonLabel="Reason"
      reasonPlaceholder="Why it ends, kept in the activity log"
      onConfirm={(reason) => void confirm(reason)}
      error={
        error ??
        (preview.isError
          ? `Who loses access could not be read: ${(preview.error as Error).message} Close this and open it again.`
          : alreadyEnded
            ? "This purchase has already ended. Close this to see the current list."
            : null)
      }
      fallbackFocus={fallbackFocus}
    />
  );
}
