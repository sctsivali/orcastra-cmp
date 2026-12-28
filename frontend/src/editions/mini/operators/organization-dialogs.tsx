"use client";

import { useId, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DialogSubmitError } from "@/components/ui/dialog-submit-error";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { SearchableSelect } from "@/components/ui/searchable-select";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useToast } from "@/hooks/use-toast";
import { api } from "@/lib/api";
import { reconcileMutationImpact } from "@/lib/mutation-coherence";
import { miniApi, type OperatorOrganization, type OrganizationPerson } from "../api";
import { IssuedCertificatesChoice, newCertificatesNeeded, useIssuedCertificates } from "./issued-certificates";
import { OPERATOR_KEYS, refreshOperators, useOperators } from "./use-operators";

const NAME_MAX = 100;

/** One write at a time, with the refusal kept in the dialog that asked for it. */
function useSubmit() {
  const inFlight = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (action: () => Promise<unknown>) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Try again.");
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  };
  return { busy, error, setError, submit };
}

export function CreateOrganizationDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: number) => void }) {
  const queryClient = useQueryClient();
  const id = useId();
  const nameRef = useRef<HTMLInputElement>(null);
  const [nameError, setNameError] = useState<string | null>(null);
  const { busy, error, submit } = useSubmit();
  const { toast } = useToast();

  const onSubmit = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const name = String(form.get("name") || "").trim();
    const description = String(form.get("description") || "").trim();
    if (!name) {
      setNameError("Enter a name, for example Acme Hosting.");
      nameRef.current?.focus();
      return;
    }
    setNameError(null);
    void submit(async () => {
      const created = await api.organizations.create({ name, description: description || undefined });
      await reconcileMutationImpact(queryClient, "organization.write", { queryKeys: OPERATOR_KEYS }).catch(() => undefined);
      onCreated(created.id);
      toast({ title: `${created.name} created` });
      onClose();
    });
  };

  return (
    <Dialog open onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Create Organization</DialogTitle>
          <DialogDescription>You run it. Add other operators and clusters to it afterwards.</DialogDescription>
        </DialogHeader>
        <form onSubmit={onSubmit} className="space-y-4 pt-2" noValidate>
          <div className="space-y-2">
            <Label htmlFor={`${id}-name`}>Name</Label>
            <Input ref={nameRef} id={`${id}-name`} name="name" autoComplete="off" maxLength={NAME_MAX} required
              placeholder="Acme Hosting…" aria-invalid={Boolean(nameError)}
              aria-describedby={nameError ? `${id}-name-error` : undefined} />
            {nameError && <p id={`${id}-name-error`} role="alert" className="text-sm text-destructive">{nameError}</p>}
          </div>
          <div className="space-y-2">
            <Label htmlFor={`${id}-description`}>Description (Optional)</Label>
            <Input id={`${id}-description`} name="description" autoComplete="off" maxLength={255} />
          </div>
          <DialogSubmitError title="The organization was not created" message={error} />
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
            <Button type="submit" disabled={busy}>
              {busy && <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />}
              Create Organization
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function AddMemberDialog({ organization, isAdmin, onClose, onAdded }: {
  organization: OperatorOrganization;
  isAdmin: boolean;
  onClose: () => void;
  onAdded: () => void;
}) {
  const queryClient = useQueryClient();
  const id = useId();
  const operators = useOperators();
  const [uuid, setUuid] = useState("");
  const [role, setRole] = useState<"partner" | "tenant">("tenant");
  const { busy, error, setError, submit } = useSubmit();
  const { toast } = useToast();

  const present = new Set(organization.members.map((person) => person.user_email.toLowerCase()));
  const candidates = (operators.data ?? []).filter((o) => o.status !== "deleted" && o.manageable && !present.has(o.email));
  const chosen = candidates.find((o) => o.uuid === uuid);
  const mayRun = isAdmin && chosen !== undefined && chosen.role !== "tenant";

  const choose = (next: string) => {
    setUuid(next);
    setError(null);
    const operator = candidates.find((o) => o.uuid === next);
    setRole(isAdmin && operator && operator.role !== "tenant" ? "partner" : "tenant");
  };

  const placeholder = operators.isLoading
    ? "Reading operators…"
    : candidates.length ? "Choose an operator" : "No operator to add";

  return (
    <Dialog open onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Add Member</DialogTitle>
          <DialogDescription>
            <span className="break-words">Add an operator to {organization.name}.</span>
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4 pt-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!chosen) return;
            void submit(async () => {
              const placed = await miniApi.placeOperator(chosen.uuid, organization.id, role);
              await refreshOperators(queryClient);
              onAdded();
              toast({
                title: `${chosen.email} added to ${organization.name}`,
                description: placed.certificates_ended
                  ? "They cannot sign in with a certificate that ended. An Administrator can issue a new one under Operators."
                  : undefined,
              });
              onClose();
            });
          }}
        >
          <div className="space-y-2">
            <Label htmlFor={`${id}-operator`}>Operator</Label>
            <SearchableSelect
              id={`${id}-operator`}
              value={uuid}
              onValueChange={choose}
              options={candidates.map((o) => ({ value: o.uuid, label: o.display_name ? `${o.display_name} (${o.email})` : o.email }))}
              placeholder={placeholder}
              searchPlaceholder="Search operators"
              emptyText="No operator matches."
              disabled={busy || candidates.length === 0}
              ariaDescribedBy={`${id}-operator-help`}
              ariaInvalid={operators.isError}
            />
            <p id={`${id}-operator-help`} className="text-xs text-muted-foreground">
              {operators.isError
                ? "The operators could not be read. Close this and refresh the page."
                : isAdmin
                  ? "Somebody new needs a certificate first, under Operators."
                  : "The Tenants you manage. For anybody else, ask an Administrator."}
            </p>
          </div>
          {chosen?.role === "tenant" && chosen.owner_org_id !== organization.id && (
            <p className="text-sm text-muted-foreground">
              A certificate issued by a Partner who does not run {organization.name} ends, because that Partner can sign in with it.
              An Administrator can then issue a new one under Operators.
            </p>
          )}
          {isAdmin && (
            <div className="space-y-2">
              <Label htmlFor={`${id}-role`}>Role in This Organization</Label>
              <Select value={role} onValueChange={(next) => setRole(next as "partner" | "tenant")} disabled={busy || !mayRun}>
                <SelectTrigger id={`${id}-role`} aria-describedby={`${id}-role-help`}><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="partner">Partner</SelectItem>
                  <SelectItem value="tenant">Tenant</SelectItem>
                </SelectContent>
              </Select>
              <p id={`${id}-role-help`} className="text-xs text-muted-foreground">
                {chosen && !mayRun
                  ? "This operator is a Tenant, so an access policy decides what they reach."
                  : "A Partner manages its Tenants and clusters. A Tenant is only a member."}
              </p>
            </div>
          )}
          <DialogSubmitError title="The operator was not added" message={error} />
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose} disabled={busy}>Cancel</Button>
            <Button type="submit" disabled={busy || !chosen}>
              {busy && <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />}
              Add Member
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export interface MemberChange {
  kind: "remove" | "partner" | "tenant";
  organization: OperatorOrganization;
  person: OrganizationPerson;
}

const KEYS_END = "The API keys and cluster certificates they made for clusters they lose stop working. This cannot be undone.";

const CHANGE_COPY: Record<MemberChange["kind"], { title: string; action: string; body: (org: string) => string }> = {
  remove: {
    title: "Remove Member",
    action: "Remove",
    body: (org) => `leaves ${org} and loses the access it gave. ${KEYS_END}`,
  },
  partner: {
    title: "Make Partner",
    action: "Make Partner",
    body: (org) => `will run ${org}: its members, its clusters, and the requests for them.`,
  },
  tenant: {
    title: "Make Tenant",
    action: "Make Tenant",
    body: (org) => `stays in ${org} and no longer runs it. ${KEYS_END}`,
  },
};

/** Confirms a change to somebody already in an organization, and keeps a refusal on screen. */
export function ChangeMemberDialog({ change, onClose }: { change: MemberChange; onClose: () => void }) {
  const queryClient = useQueryClient();
  const { busy, error, submit } = useSubmit();
  const { toast } = useToast();
  const { kind, organization, person } = change;
  const copy = CHANGE_COPY[kind];
  // Somebody who ran it could issue certificates for its Tenants.
  const issued = useIssuedCertificates(
    kind !== "partner" && person.role === "partner" ? { email: person.user_email, organizationId: organization.id } : null,
  );

  const confirm = () =>
    void submit(async () => {
      if (kind === "remove" && person.role === "partner") {
        await miniApi.removeIssuer(organization.id, person.user_email, issued.end);
      } else if (kind === "remove") {
        await api.organizations.removeMember(String(organization.id), person.user_email);
      } else if (person.operator_uuid) {
        await miniApi.placeOperator(person.operator_uuid, organization.id, kind, issued.end);
      }
      await reconcileMutationImpact(queryClient, "organization.write", { queryKeys: OPERATOR_KEYS }).catch(() => undefined);
      toast({
        title: kind === "remove"
          ? `${person.user_email} removed from ${organization.name}`
          : `${person.user_email} is now a ${kind === "partner" ? "Partner" : "Tenant"} of ${organization.name}`,
        description: newCertificatesNeeded(issued.ended),
      });
      onClose();
    });

  return (
    <AlertDialog open onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{copy.title}</AlertDialogTitle>
          <AlertDialogDescription className="break-words">
            <span className="font-medium text-foreground">{person.user_email}</span> {copy.body(organization.name)}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <IssuedCertificatesChoice issued={issued} disabled={busy} />
        <DialogSubmitError title="The change was not made" message={error} />
        <AlertDialogFooter>
          <AlertDialogCancel disabled={busy}>Cancel</AlertDialogCancel>
          <AlertDialogAction
            disabled={busy || issued.checking}
            onClick={(event) => { event.preventDefault(); confirm(); }}
            className={kind === "partner" ? undefined : "bg-destructive text-destructive-foreground hover:bg-destructive/90"}
          >
            {busy && <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />}
            {copy.action}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
