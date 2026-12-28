"use client";

import { useEffect, useId, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { useActorQueryScope } from "@/hooks/use-query-scope";
import { miniApi, type OperatorRole } from "../api";

/** Somebody about to lose access: with this role left, or without this organization. */
export interface LosingAccess {
  email: string;
  role?: OperatorRole;
  organizationId?: number;
}

/**
 * Whoever issues a certificate is handed its key, and keeps it when their own access ends. Reads whose
 * certificates that is about, and holds the choice to end them with the change.
 */
export function useIssuedCertificates(losing: LosingAccess | null) {
  const { scopeKey } = useActorQueryScope();
  const [chosen, setChosen] = useState(true);
  const key = losing ? `${losing.email} ${losing.role ?? ""} ${losing.organizationId ?? ""}` : "";
  useEffect(() => setChosen(true), [key]);
  const { data, isPending, isError } = useQuery({
    queryKey: ["mini-operators", scopeKey, "issued", key],
    queryFn: () => miniApi.listIssuedCertificates(losing!),
    enabled: losing !== null,
    staleTime: 0,
    gcTime: 0,
    retry: 1,
  });
  const read = losing !== null && !isPending && !isError ? data : [];
  const others = read.filter((certificate) => certificate.manageable && !certificate.current);
  const beyond = [...new Set(read.filter((certificate) => !certificate.manageable).map((certificate) => certificate.operator_email))];
  const failed = losing !== null && isError;
  const end = chosen && (failed || others.length > 0);
  return {
    checking: losing !== null && isPending,
    failed,
    others,
    /** Operators whose certificate only an Administrator can end. */
    beyond,
    ownIsOne: read.some((certificate) => certificate.current),
    chosen,
    setChosen,
    /** Send this with the change. */
    end,
    /** For the message afterwards: who cannot sign in with what they have. */
    ended: end ? new Set(others.map((certificate) => certificate.operator_email)).size : 0,
  };
}

/** What to say once it is done, or nothing when every other operator still signs in as before. */
export function newCertificatesNeeded(operators: number): string | undefined {
  if (operators === 0) return undefined;
  return operators === 1
    ? "1 operator needs a new certificate. Issue it under Operators."
    : `${operators} operators need a new certificate. Issue them under Operators.`;
}

export function IssuedCertificatesChoice({ issued, disabled }: {
  issued: ReturnType<typeof useIssuedCertificates>;
  disabled: boolean;
}) {
  const id = useId();
  const { checking, failed, others, beyond, ownIsOne, chosen, setChosen } = issued;
  if (checking) return <p role="status" className="text-sm text-muted-foreground">Checking which certificates they issued to others…</p>;
  if (!failed && others.length === 0 && beyond.length === 0 && !ownIsOne) return null;

  const counts = new Map<string, number>();
  for (const { operator_email: email } of others) counts.set(email, (counts.get(email) ?? 0) + 1);

  return (
    <div className="space-y-3 rounded-md border p-3" data-testid="issued-certificates">
      {(failed || others.length > 0) && (
        <>
          <div className="flex items-start gap-2">
            <Checkbox id={`${id}-end`} className="mt-0.5" checked={chosen} disabled={disabled}
              onCheckedChange={(next) => setChosen(next === true)} aria-describedby={`${id}-why`} />
            <Label htmlFor={`${id}-end`} className="leading-5">
              {others.length === 1 ? "End the sign-in certificate they issued to somebody else"
                : others.length > 1 ? `End the ${others.length} sign-in certificates they issued to others`
                  : "End the sign-in certificates they issued to others"}
            </Label>
          </div>
          <p id={`${id}-why`} className="text-sm text-muted-foreground">
            {failed && "The list could not be read. "}
            They were given the key with each one and could still sign in with it. Whoever uses it now needs a new certificate.
          </p>
        </>
      )}
      {counts.size > 0 && (
        <ul aria-label="Operators whose certificate they issued" tabIndex={0}
          className="max-h-32 space-y-1 overflow-y-auto rounded-sm text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
          {[...counts].map(([email, count]) => (
            <li key={email} className="break-all">{email}{count > 1 && <span className="text-muted-foreground"> ({count} certificates)</span>}</li>
          ))}
        </ul>
      )}
      {beyond.length > 0 && (
        <p className="break-words text-sm">
          They also issued a certificate to {beyond.join(", ")}, whom another organization manages. It stays active.
          Ask an Administrator to revoke it.
        </p>
      )}
      {ownIsOne && (
        <p className="text-sm">
          They also issued the certificate you are signed in with. It stays active, or you would be signed out now.
          Issue yourself another one, sign in with it, and then revoke this one.
        </p>
      )}
    </div>
  );
}
