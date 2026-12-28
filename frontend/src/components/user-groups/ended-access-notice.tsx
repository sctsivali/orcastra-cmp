"use client";

import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { Clock, KeyRound } from "lucide-react";
import { PeopleNotice } from "@/components/user-groups/people-notice";
import { api } from "@/lib/api";
import { formatDateTime, plural } from "@/lib/utils";
import type { EndedAccessEntry } from "@/types/api";

/** What does not answer, by the server's reason code (services/ended_access.py). */
const WAITS_FOR: Record<string, (entry: EndedAccessEntry) => string> = {
  cluster_unreachable: (entry) => `${entry.clusters.join(", ")} did not answer`,
  // An administrator lists and deletes other people's keys under My Keys.
  cluster_unregistered: (entry) =>
    `${entry.clusters.join(", ")} is no longer registered here. Remove the certificate on that server, then an administrator can delete it under My Keys`,
  key_store_unavailable: () => "the key store did not answer",
  role_unknown: () => "the identity provider did not answer",
};

const personKey = (entry: EndedAccessEntry) =>
  `${entry.organization_id}:${entry.user_email}:${entry.reason}`;

// Not "removed": somebody whose Partner role was lowered is still in the organization.
const lostAccess = (entry: EndedAccessEntry) =>
  `lost access ${entry.organization_name ? `to ${entry.organization_name} ` : ""}on ${formatDateTime(entry.requested_at)}`;

/** People who lost access and whose API keys or cluster certificates still work. Silent when everything has ended. */
export function EndedAccessNotice({ read = api.userGroups.listEndedAccess }: {
  /** Where an edition without User Groups reads it from. Keep it stable between renders. */
  read?: () => Promise<EndedAccessEntry[]>;
}) {
  const { data, isError } = useQuery({
    queryKey: ["user-groups", "ended-access"],
    queryFn: () => read(),
    refetchInterval: (query) => (query.state.data?.some((entry) => entry.state === "waiting") ? 15_000 : false),
  });
  if (isError && !data) {
    return (
      <p role="status" className="mb-4 text-sm text-muted-foreground">
        Could not read whether the keys of people who lost access have ended. Refresh the page to try again.
      </p>
    );
  }
  const kept = data?.filter((entry) => entry.state === "kept") ?? [];
  // Without a reason nothing has gone wrong: the keys end within moments.
  const stuck = data?.filter((entry) => entry.state === "waiting" && entry.reason) ?? [];
  if (kept.length + stuck.length === 0) return null;
  const keyCount = new Set(kept.flatMap((entry) => entry.keys)).size;

  return (
    <div className="mb-4 space-y-3">
      {kept.length > 0 && (
        <PeopleNotice
          icon={KeyRound}
          title={`${plural(keyCount, "OrcaHub connection key needs", "OrcaHub connection keys need")} a new secret`}
          testId="ended-access-kept"
          people={kept.map((entry) => ({
            key: personKey(entry),
            email: entry.user_email,
            detail: `${lostAccess(entry)} and may still know the secret of ${entry.keys.join(", ")}`,
          }))}
        >
          Ending such a key would stop sales and member sync for the whole organization, so it still works.
          Rotate its secret under{" "}
          <Link href="/settings/integrations" className="underline underline-offset-4 hover:text-foreground">
            API Keys
          </Link>
          {" "}or ask an administrator to, then enter the new secret in OrcaHub.
        </PeopleNotice>
      )}
      {stuck.length > 0 && (
        <PeopleNotice
          icon={Clock}
          title={`Keys of ${plural(stuck.length, "person", "people")} who lost access may still work`}
          testId="ended-access-waiting"
          people={stuck.map((entry) => ({
            key: personKey(entry),
            email: entry.user_email,
            detail: `${lostAccess(entry)}: ${WAITS_FOR[entry.reason ?? ""]?.(entry) ?? "not finished yet"}`,
          }))}
        >
          Orcastra keeps trying until the API keys and cluster certificates they made have ended.
        </PeopleNotice>
      )}
    </div>
  );
}
