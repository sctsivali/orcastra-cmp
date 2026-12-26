"use client";

import * as React from "react";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useRegistrationOrganizations } from "@/hooks/use-lxd";
import { cn } from "@/lib/utils";
import type { ClusterRegisterRequest, RegistrationPlace } from "@/types/api";

/** The Select needs a value for the entry without an organization. */
const OWN_NAME = "own-name";
const keyOf = (place: RegistrationPlace) => (place.organization_id === null ? OWN_NAME : String(place.organization_id));
const labelOf = (place: RegistrationPlace) => place.name ?? "Your account only";

/**
 * Who a new cluster will belong to. What the page shows is what it sends, so a change on the server
 * while the form is open is answered instead of quietly sending the cluster somewhere else.
 */
export function useRegistrationOrganization() {
  const { data, isError } = useRegistrationOrganizations();
  const [picked, setPicked] = React.useState<string>();
  const [asked, setAsked] = React.useState(false);
  const triggerRef = React.useRef<HTMLButtonElement>(null);

  const options = data?.options ?? [];
  const shown = options.find((place) => keyOf(place) === picked) ?? data?.default ?? undefined;
  // Somebody else put them in an organization, so nothing is assumed.
  const hasToSay = Boolean(data) && !shown;

  const fields: Pick<ClusterRegisterRequest, "organization_id" | "own_name"> = !shown
    ? {}
    : shown.organization_id === null
      ? { own_name: true }
      : { organization_id: shown.organization_id };

  return {
    fields,
    /** False, and the field says so, while the person still has to say who the cluster belongs to. */
    ready: () => {
      setAsked(hasToSay);
      if (hasToSay) triggerRef.current?.focus();
      return !hasToSay;
    },
    field: { options, shown, isError, triggerRef, missing: asked && hasToSay, onPick: setPicked },
  };
}

type FieldProps = ReturnType<typeof useRegistrationOrganization>["field"] & {
  id: string;
  disabled?: boolean;
};

function helpFor(shown: RegistrationPlace | undefined, options: RegistrationPlace[]): string {
  if (!shown) {
    return options.length > 0
      ? "Somebody else added you to an organization, so nothing is picked for you."
      : "Loading your organizations…";
  }
  if (shown.organization_id === null) return "Only you and administrators can manage this cluster.";
  const added = shown.added_by ? ` ${shown.added_by} added you to it.` : "";
  return shown.runs
    ? `Everyone who runs ${shown.name} can manage this cluster.${added}`
    : `This hands the cluster to the people who run ${shown.name}. After you register it, only they can change or remove it.${added}`;
}

/** Who a new cluster belongs to. One possible place is stated, several are offered. */
export function RegistrationOrganizationSelect({
  id, options, shown, isError, triggerRef, missing, onPick, disabled,
}: FieldProps) {
  const helpId = `${id}-help`;
  const errorId = `${id}-error`;

  if (isError || options.length < 2) {
    return (
      <div className="space-y-2">
        <p className="text-sm font-medium">Belongs To</p>
        {!isError && shown && <p className="break-words text-sm">{labelOf(shown)}</p>}
        <p className="text-xs text-muted-foreground">
          {isError
            ? "Your organizations could not be loaded. The page names who the cluster belongs to after you register it."
            : helpFor(shown, options)}
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <Label htmlFor={id}>
        Belongs To <span className="text-destructive">*</span>
      </Label>
      <Select
        value={shown ? keyOf(shown) : ""}
        onValueChange={(next) => {
          // Radix's hidden native select can report "" inside a form, which is no choice.
          if (next) onPick(next);
        }}
        disabled={disabled}
      >
        <SelectTrigger
          id={id}
          ref={triggerRef}
          aria-invalid={missing}
          aria-describedby={cn(missing && errorId, helpId)}
        >
          <SelectValue placeholder="Not chosen yet" />
        </SelectTrigger>
        <SelectContent>
          {options.map((place) => (
            <SelectItem key={keyOf(place)} value={keyOf(place)}>{labelOf(place)}</SelectItem>
          ))}
        </SelectContent>
      </Select>
      {missing && (
        <p id={errorId} className="text-sm text-destructive">Choose who this cluster belongs to</p>
      )}
      <p id={helpId} aria-live="polite" className="break-words text-xs text-muted-foreground">{helpFor(shown, options)}</p>
    </div>
  );
}
