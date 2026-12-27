"use client";

import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Clock, type LucideIcon } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { api } from "@/lib/api";
import { formatDateTime, plural } from "@/lib/utils";
import type { MemberRemovalEntry } from "@/types/api";

/** People removed here whom OrcaHub has not removed yet, or refused to (services/member_removals.py). */
export function MemberRemovalsNotice() {
  const { data, isError } = useQuery({
    queryKey: ["user-groups", "removals"],
    queryFn: () => api.userGroups.listRemovals(),
    // Read again only while something is still on its way.
    refetchInterval: (query) => (query.state.data?.some((entry) => entry.state === "waiting") ? 15_000 : false),
  });
  const waiting = data?.filter((entry) => entry.state === "waiting") ?? [];
  const refused = data?.filter((entry) => entry.state === "refused") ?? [];
  if (isError && !data) {
    return (
      <p role="status" className="mb-4 text-sm text-muted-foreground">
        Could not read which removals still wait for OrcaHub. Refresh the page to try again.
      </p>
    );
  }
  if (waiting.length + refused.length === 0) return null;

  return (
    <div className="mb-4 space-y-3">
      {waiting.length > 0 && (
        <Removals
          icon={Clock}
          entries={waiting}
          title={`${plural(waiting.length, "removal is", "removals are")} waiting for OrcaHub`}
          testId="removals-waiting"
        >
          These people are already out of the organization here. Orcastra keeps sending the removal until
          OrcaHub takes it. Removing them in OrcaHub yourself also ends the wait.
        </Removals>
      )}
      {refused.length > 0 && (
        <Removals
          icon={AlertTriangle}
          entries={refused}
          title={`OrcaHub refused ${plural(refused.length, "removal")}`}
          testId="removals-refused"
        >
          OrcaHub can add these people again. To remove them for good, remove them in OrcaHub.
        </Removals>
      )}
    </div>
  );
}

function Removals({ icon: Icon, entries, title, testId, children }: {
  icon: LucideIcon;
  entries: MemberRemovalEntry[];
  title: string;
  testId: string;
  children: React.ReactNode;
}) {
  return (
    <Alert variant="warning" role="status" data-testid={testId}>
      <Icon className="h-4 w-4" aria-hidden="true" />
      <AlertDescription className="space-y-3">
        <div className="space-y-1">
          <p className="font-medium">{title}</p>
          <p className="text-muted-foreground">{children}</p>
        </div>
        {/* Bounded, so a long outage never pushes the user list off the screen. */}
        <ul className="max-h-48 space-y-1 overflow-y-auto" tabIndex={entries.length > 4 ? 0 : undefined} aria-label={title}>
          {entries.map((entry) => (
            <li key={`${entry.organization_id}:${entry.user_email}`} className="break-words">
              <span className="font-medium">{entry.user_email}</span>
              <span className="text-muted-foreground">
                {" "}from {entry.organization_name}, removed {formatDateTime(entry.requested_at)}
              </span>
            </li>
          ))}
        </ul>
      </AlertDescription>
    </Alert>
  );
}
