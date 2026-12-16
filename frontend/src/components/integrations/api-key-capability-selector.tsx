"use client";

import * as React from "react";
import { FileKey2, ShieldAlert } from "lucide-react";

import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Label } from "@/components/ui/label";
import { useCredentialSources } from "@/hooks/use-credential-sources";
import { usePermissions } from "@/hooks/use-permissions";
import { cn, plural } from "@/lib/utils";
import type { CapabilityOption } from "@/types";

interface ApiKeyCapabilitySelectorProps {
  capabilities: CapabilityOption[];
  selected: string[];
  onToggle: (capability: string) => void;
  disabled?: boolean;
}

// Which endpoint families a key may use, as opposed to which clusters it may reach. The two
// compose: a key needs lxd.proxy to use the proxy at all, and still needs the right per-cluster
// level once it is there. The label wraps the input, so the whole row is a pointer target.
export function ApiKeyCapabilitySelector({
  capabilities,
  selected,
  onToggle,
  disabled = false,
}: ApiKeyCapabilitySelectorProps) {
  const safeList = Array.isArray(capabilities) ? capabilities : [];

  // The server flags the capabilities that reach inside a running guest. Ticking one here is
  // not enough on its own: without the organization's consent, the first call answers 403.
  const needsOrgConsent = safeList.some(
    (capability) => capability?.never_inherited && selected.includes(capability.name),
  );

  // instance.credentials reads nothing until an administrator lists a source, so say so where
  // the capability is granted rather than leave the first call to answer 404.
  const { isAdmin } = usePermissions();
  const readsCredentials = selected.includes("instance.credentials");
  const sourcesQuery = useCredentialSources(isAdmin && readsCredentials);
  const enabledSources = (sourcesQuery.data?.sources ?? []).filter((source) => source.enabled).length;

  return (
    <div className="space-y-2">
      <Label>Capabilities</Label>
      <div className="space-y-2 rounded-md border p-3">
        {safeList.length === 0 ? (
          <p className="py-4 text-center text-sm text-muted-foreground">
            No capabilities available.
          </p>
        ) : (
          safeList.map((capability) => {
            if (!capability || typeof capability.name !== "string") return null;
            const name = capability.name;
            const isSelected = selected.includes(name);

            return (
              <label
                key={name}
                htmlFor={`capability-${name}`}
                className={cn(
                  "flex items-start gap-3 rounded-md p-2 transition-colors",
                  disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer",
                  isSelected
                    ? "border border-primary bg-primary/10"
                    : "bg-muted/50 hover:bg-muted"
                )}
              >
                <input
                  type="checkbox"
                  id={`capability-${name}`}
                  checked={isSelected}
                  onChange={() => onToggle(name)}
                  disabled={disabled}
                  className="mt-0.5 h-4 w-4 rounded border-primary text-primary focus:ring-primary"
                />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-sm font-medium">{name}</span>
                    {capability.elevated && (
                      <Badge variant="caution" className="gap-1 px-2">
                        <ShieldAlert className="h-3 w-3" aria-hidden="true" />
                        {capability.elevated_reason ?? "Needs a deliberate decision"}
                      </Badge>
                    )}
                    {capability.never_inherited && (
                      <Badge variant="muted" className="px-2">
                        Grant explicitly
                      </Badge>
                    )}
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {capability.description}
                  </p>
                </div>
              </label>
            );
          })
        )}
      </div>
      {needsOrgConsent && (
        <Alert>
          <ShieldAlert className="h-4 w-4" aria-hidden="true" />
          <AlertDescription>
            Granting this on the key is not enough on its own. Reaching inside a running guest also
            needs the organization&apos;s own consent, set on the Desktop Control card in this tab,
            and a cluster shared with another organization needs every one of them to agree.
          </AlertDescription>
        </Alert>
      )}
      {readsCredentials && (
        <p className="flex items-start gap-2 text-xs text-muted-foreground" data-credential-sources-hint>
          <FileKey2 className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>
            instance.credentials reads only the sources listed under Settings, Integrations, App
            Credentials, in projects where this key has write access.
            {isAdmin && sourcesQuery.data && enabledSources === 0 && " None is turned on yet, so add one before the integration calls."}
          </span>
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        Selected: {selected.length} of {plural(safeList.length, "capability", "capabilities")}
      </p>
    </div>
  );
}
