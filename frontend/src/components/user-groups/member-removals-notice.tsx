"use client";

import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Clock } from "lucide-react";
import { PeopleNotice } from "@/components/user-groups/people-notice";
import { api } from "@/lib/api";
import { formatDateTime, plural } from "@/lib/utils";
import type { MemberRemovalEntry } from "@/types/api";

const asPerson = (entry: MemberRemovalEntry) => ({
  key: `${entry.organization_id}:${entry.user_email}`,
  email: entry.user_email,
  detail: `from ${entry.organization_name}, removed ${formatDateTime(entry.requested_at)}`,
});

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
        <PeopleNotice
          icon={Clock}
          people={waiting.map(asPerson)}
          title={`${plural(waiting.length, "removal is", "removals are")} waiting for OrcaHub`}
          testId="removals-waiting"
        >
          These people are already out of the organization here. Orcastra keeps sending the removal until
          OrcaHub takes it. Removing them in OrcaHub yourself also ends the wait.
        </PeopleNotice>
      )}
      {refused.length > 0 && (
        <PeopleNotice
          icon={AlertTriangle}
          people={refused.map(asPerson)}
          title={`OrcaHub refused ${plural(refused.length, "removal")}`}
          testId="removals-refused"
        >
          OrcaHub can add these people again. To remove them for good, remove them in OrcaHub.
        </PeopleNotice>
      )}
    </div>
  );
}
