"use client";

import { UserPlus } from "lucide-react";
import { IntentLink } from "@/components/navigation/route-intent";
import { Button } from "@/components/ui/button";
import { useClusterAccessToAnswer } from "@/hooks/use-cluster-access";
import { plural } from "@/lib/utils";
import { AccessMessage, ClusterId } from "./access-message";

export const ACCESS_REQUESTS_HREF = "/settings/user-groups?section=requests";

/** On the Clusters page, while someone waits for an answer from the caller. */
export function AccessRequestsNotice({ className }: { className?: string }) {
  const { data } = useClusterAccessToAnswer();
  const waiting = data?.requests.filter((r) => r.state === "pending") ?? [];
  const [first] = waiting;
  if (!first) return null;
  return (
    <div className={className}>
      <AccessMessage
        icon={UserPlus}
        tone="waiting"
        title={waiting.length === 1 ? "Someone Is Asking for Access" : `${waiting.length} Access Requests Need Your Answer`}
        testId="cluster-access-notice"
        actions={
          <Button asChild variant="outline" size="sm">
            <IntentLink href={ACCESS_REQUESTS_HREF}>
              {waiting.length === 1 ? "Review Request" : "Review Requests"}
            </IntentLink>
          </Button>
        }
      >
        <p>
          <span className="break-all">{first.requester_email}</span> wants access to{" "}
          <ClusterId>{first.cluster_id}</ClusterId>
          {waiting.length > 1 ? `, and ${plural(waiting.length - 1, "more request")} ${waiting.length === 2 ? "waits" : "wait"}.` : "."}
        </p>
      </AccessMessage>
    </div>
  );
}
