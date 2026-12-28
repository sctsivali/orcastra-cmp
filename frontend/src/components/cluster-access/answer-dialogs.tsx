"use client";

import * as React from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { DialogSubmitError } from "@/components/ui/dialog-submit-error";
import { Label } from "@/components/ui/label";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { useApproveAccess, useDeclineAccess, useRemoveViewer } from "@/hooks/use-cluster-access";
import { toast } from "@/hooks/use-toast";
import type {
  AccessHolder, AccessLevel, AccessRequestToAnswer, ClusterViewer,
} from "@/lib/cluster-access";
import { MEMBERS_SCREEN } from "@/lib/edition";
import { cn } from "@/lib/utils";
import { ClusterId, MatchCode } from "./access-message";

const messageOf = (error: unknown): string | null =>
  error ? (error instanceof Error ? error.message : "Try again.") : null;

/** Run a submit once, however many clicks reach it before the button is disabled. */
function useOnce() {
  const inFlight = React.useRef(false);
  return React.useCallback(async (run: () => Promise<unknown>) => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      await run();
    } catch {
      // Shown in the dialog from the mutation's error.
    } finally {
      inFlight.current = false;
    }
  }, []);
}

const BLOCKED: Record<NonNullable<AccessHolder["full_access_blocked"]>, (name: string) => string> = {
  needs_partner: (name) => `OrcaHub manages ${name}, so only one of its partners can give Full Access.`,
  no_organization: () => "This cluster belongs to a person, not to an organization, so there is nothing to join.",
};

function fullAccessText(holder: AccessHolder): string {
  const name = holder.name ?? "the organization";
  if (holder.full_access_blocked) return BLOCKED[holder.full_access_blocked](name);
  return holder.synced
    ? `Join ${name} as a partner: every cluster it has, its API keys and members, and its customers, earnings and payouts in OrcaHub.`
    : `Join ${name} as a partner: every cluster it has, its API keys and its members.`;
}

function LevelOption({
  value, checked, disabled, onSelect, title, children,
}: {
  value: AccessLevel;
  checked: boolean;
  disabled?: boolean;
  onSelect: (value: AccessLevel) => void;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <Label
      className={cn(
        "flex cursor-pointer items-start gap-2.5 rounded-md border p-3 font-normal",
        checked && "border-primary",
        disabled && "cursor-not-allowed",
      )}
    >
      <input
        type="radio"
        name="cluster-access-level"
        value={value}
        className="mt-1"
        checked={checked}
        disabled={disabled}
        onChange={() => onSelect(value)}
      />
      <span className="min-w-0 space-y-0.5">
        <span className={cn("block text-sm font-medium", disabled && "text-muted-foreground")}>{title}</span>
        <span className="block text-xs leading-relaxed text-muted-foreground">{children}</span>
      </span>
    </Label>
  );
}

interface AnswerDialogProps {
  onClose: () => void;
  /** Where focus goes when the answer removed the row it came from. */
  fallbackFocus: React.RefObject<HTMLElement | null>;
}

export interface ApproveTarget {
  requestId: string;
  clusterId: string;
  email: string;
  organizations: AccessHolder[];
  /** Shown only while the person still has to be recognised. */
  matchCode?: string;
  /** They already look at the cluster, so the only thing left to give is Full Access. */
  raising: boolean;
}

/** Let someone look at a cluster, or make them a partner of the organization that runs it. */
export function ApproveAccessDialog({ target, onClose, fallbackFocus }: AnswerDialogProps & { target: ApproveTarget }) {
  const approve = useApproveAccess();
  const once = useOnce();
  const fieldId = React.useId();
  const { organizations, raising } = target;
  // With several, the answer is given for one of them, so none is preselected.
  const [chosen, setChosen] = React.useState<string>(organizations.length === 1 ? "0" : "");
  const holder = chosen === "" ? undefined : organizations[Number(chosen)];
  const [picked, setPicked] = React.useState<AccessLevel>(raising ? "full" : "view");
  const fullBlocked = Boolean(holder?.full_access_blocked);
  const level: AccessLevel = !raising && fullBlocked ? "view" : picked;
  const ready = Boolean(holder) && !(level === "full" && fullBlocked);

  const submit = () =>
    once(async () => {
      if (!holder || !ready) return;
      const answer = await approve.mutateAsync({
        id: target.requestId,
        level,
        ...(organizations.length > 1 && holder.id !== null ? { organization_id: holder.id } : {}),
      });
      const waits = answer.requests.some((r) => r.id === target.requestId);
      toast({
        title: level === "view" ? `${target.email} can view the cluster` : `Full Access approved for ${target.email}`,
        description: waits
          ? "OrcaHub is adding them to the organization. This list shows when that is done."
          : undefined,
      });
      onClose();
    });

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !approve.isPending) onClose(); }}>
      <DialogContent fallbackFocus={fallbackFocus}>
        <DialogHeader className="pb-4">
          <DialogTitle className="break-words pr-8">
            {raising ? `Give ${target.email} Full Access?` : `Give ${target.email} Access?`}
          </DialogTitle>
          <DialogDescription>
            To cluster <ClusterId>{target.clusterId}</ClusterId>.
          </DialogDescription>
        </DialogHeader>
        <DialogBody className="space-y-4">
          {organizations.length > 1 && (
            <div className="space-y-1.5">
              <Label htmlFor={`${fieldId}-org`}>Answer for</Label>
              <SearchableSelect
                id={`${fieldId}-org`}
                value={chosen}
                onValueChange={setChosen}
                options={organizations.map((option, index) => ({
                  value: String(index),
                  label: option.name ?? "The person who registered it",
                }))}
                placeholder="Choose an organization"
              />
              <p id={`${fieldId}-why`} className="text-xs text-muted-foreground">
                Several organizations registered this cluster.
                {!holder && " Choose the one you answer for to go on."}
              </p>
            </div>
          )}
          {raising ? (
            holder && <p className="text-sm">{fullAccessText(holder)}</p>
          ) : (
            <div role="radiogroup" aria-labelledby={`${fieldId}-level`} className="space-y-2">
              <p id={`${fieldId}-level`} className="text-sm font-medium">What can they do?</p>
              <LevelOption value="view" title="View Only" checked={level === "view"} onSelect={setPicked}>
                See this cluster, its projects and its instances, customers&apos; projects included. They cannot
                change anything or open a console.
              </LevelOption>
              <LevelOption
                value="full" title="Full Access" checked={level === "full"} onSelect={setPicked}
                disabled={!holder || fullBlocked}
              >
                {holder ? fullAccessText(holder) : "Choose the organization first."}
              </LevelOption>
            </div>
          )}
          {target.matchCode && (
            <div className="rounded-md bg-muted p-3 text-sm">
              <p className="font-medium">Ask them for their code</p>
              <p className="mt-0.5">
                Their screen shows <MatchCode>{target.matchCode}</MatchCode>. If they see another code or did not
                ask, decline.
              </p>
            </div>
          )}
          <p className="text-xs text-muted-foreground">
            {level === "view"
              ? "You can remove View Only here at any time."
              : holder?.synced
                ? "To take Full Access back, ask an OrcaHub administrator: partners are removed there, not here."
                : `To take Full Access back, remove them under ${MEMBERS_SCREEN}.`}
          </p>
        </DialogBody>
        <DialogSubmitError message={messageOf(approve.error)} />
        <DialogFooter className="gap-2 pt-4 sm:gap-0">
          <Button type="button" variant="outline" onClick={onClose} disabled={approve.isPending}>
            Cancel
          </Button>
          <Button
            type="button" onClick={() => void submit()} disabled={!ready || approve.isPending}
            aria-describedby={holder ? undefined : `${fieldId}-why`}
          >
            {approve.isPending ? "Approving…" : raising ? "Give Full Access" : "Approve Access"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Decline a request, or close one OrcaHub did not finish. */
export function DeclineAccessDialog({
  request, onClose, fallbackFocus,
}: AnswerDialogProps & { request: AccessRequestToAnswer }) {
  const decline = useDeclineAccess();
  const once = useOnce();
  const closing = request.state !== "pending";
  const submit = () =>
    once(async () => {
      await decline.mutateAsync(request.id);
      toast({ title: closing ? "Request closed" : "Request declined", description: request.requester_email });
      onClose();
    });

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !decline.isPending) onClose(); }}>
      <DialogContent fallbackFocus={fallbackFocus}>
        <DialogHeader>
          <DialogTitle>{closing ? "Close This Request?" : "Decline This Request?"}</DialogTitle>
          <DialogDescription className="break-words">
            For cluster <ClusterId>{request.cluster_id}</ClusterId>.{" "}
            {!closing
              ? `${request.requester_email} gets no access and sees that the request was declined, not who declined it. They can ask again after 24 hours.`
              : request.has_view_only
                ? `${request.requester_email} keeps View Only on it. If OrcaHub already added them or sent an invitation, that stays: undo it in OrcaHub.`
                : `${request.requester_email} sees that the request was declined. If OrcaHub already added them or sent an invitation, that stays: undo it in OrcaHub.`}
          </DialogDescription>
        </DialogHeader>
        <DialogSubmitError message={messageOf(decline.error)} />
        <DialogFooter className="gap-2 pt-4 sm:gap-0">
          <Button type="button" variant="outline" onClick={onClose} disabled={decline.isPending}>
            Cancel
          </Button>
          <Button type="button" variant="destructive" onClick={() => void submit()} disabled={decline.isPending}>
            {closing
              ? decline.isPending ? "Closing…" : "Close Request"
              : decline.isPending ? "Declining…" : "Decline Request"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** End someone's View Only access. */
export function RemoveViewerDialog({ viewer, onClose, fallbackFocus }: AnswerDialogProps & { viewer: ClusterViewer }) {
  const remove = useRemoveViewer();
  const once = useOnce();
  const submit = () =>
    once(async () => {
      await remove.mutateAsync(viewer.id);
      toast({ title: "Access removed", description: `${viewer.user_email} no longer sees ${viewer.cluster_id}.` });
      onClose();
    });

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !remove.isPending) onClose(); }}>
      <DialogContent fallbackFocus={fallbackFocus}>
        <DialogHeader>
          <DialogTitle>Remove View Only Access?</DialogTitle>
          <DialogDescription className="break-words">
            {viewer.user_email} stops seeing <ClusterId>{viewer.cluster_id}</ClusterId> right away. They can ask
            for access again.
          </DialogDescription>
        </DialogHeader>
        <DialogSubmitError message={messageOf(remove.error)} />
        <DialogFooter className="gap-2 pt-4 sm:gap-0">
          <Button type="button" variant="outline" onClick={onClose} disabled={remove.isPending}>
            Cancel
          </Button>
          <Button type="button" variant="destructive" onClick={() => void submit()} disabled={remove.isPending}>
            {remove.isPending ? "Removing…" : "Remove Access"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
