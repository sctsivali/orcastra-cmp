"use client";

import * as React from "react";
import { AlertTriangle, CheckCircle2, Clock, Info, Lock, Mail, XCircle } from "lucide-react";
import { IntentLink } from "@/components/navigation/route-intent";
import { Button } from "@/components/ui/button";
import { useAskForAccess, useClusterArrival, useMyClusterAccess } from "@/hooks/use-cluster-access";
import { refusalOf, type MyAccessRequest } from "@/lib/cluster-access";
import { inventoryLinks } from "@/lib/inventory-links";
import { formatDateTime } from "@/lib/utils";
import {
  AccessMessage, Aside, ClusterId, MatchCode, type AccessMessageProps,
} from "./access-message";
import { useDismissedRequests } from "./use-dismissed-requests";

const SETTLED = new Set(["approved", "declined", "expired"]);

type Message = Pick<AccessMessageProps, "icon" | "tone" | "title"> & { body: React.ReactNode };

/** Where a request stands, in words for the person who asked. */
function describe(request: MyAccessRequest): Message {
  const cluster = <ClusterId>{request.cluster_id}</ClusterId>;
  switch (request.state) {
    case "pending":
      return {
        icon: Clock, tone: "waiting", title: "Request Sent",
        body: (
          <>
            <p>The people who run {cluster} can now approve or decline. The answer shows here.</p>
            {request.match_code && (
              <p>
                Tell them your code: <MatchCode>{request.match_code}</MatchCode>. They compare it before they approve.
              </p>
            )}
            <Aside>The request expires on {formatDateTime(request.expires_at)}.</Aside>
          </>
        ),
      };
    case "delivering":
    case "waiting":
      if (request.next_step === "accept_invitation") {
        return {
          icon: Mail, tone: "waiting", title: "Accept Your OrcaHub Invitation",
          body: (
            <>
              <p>
                Your request for {cluster} was approved, and OrcaHub sent an invitation to your email
                address. Open the link in that message to accept it.
              </p>
              <Aside>The cluster appears in your Clusters list a few minutes after that.</Aside>
            </>
          ),
        };
      }
      return {
        icon: Clock, tone: "waiting", title: "Approved, Waiting for OrcaHub",
        body: (
          <>
            <p>
              Your request for {cluster} was approved, and OrcaHub is adding you to the organization.
              This usually takes a few minutes and sometimes more than 30.
            </p>
            <Aside>You do not need to do anything.</Aside>
          </>
        ),
      };
    case "failed":
      if (request.next_step === "create_account") {
        return {
          icon: AlertTriangle, tone: "bad", title: "You Need an OrcaHub Account",
          body: (
            <p>
              Your request for {cluster} was approved, but OrcaHub has no account for your email address.
              Create one with the same address, then ask the person who approved it to try again.
            </p>
          ),
        };
      }
      return {
        icon: AlertTriangle, tone: "bad", title: "Approved, but Not Finished",
        body: (
          <>
            <p>
              Your request for {cluster} was approved, but you could not be added yet. The person who
              approved it can see the reason and try again.
            </p>
            <Aside>You do not need to send a new request.</Aside>
          </>
        ),
      };
    case "approved":
      return request.level === "full"
        ? {
            icon: CheckCircle2, tone: "good", title: "You Have Full Access",
            body: (
              <p>
                You are now a partner of {request.organization_name ?? "the organization that runs it"}, and{" "}
                {cluster} is in your Clusters list.
              </p>
            ),
          }
        : {
            icon: CheckCircle2, tone: "good", title: "You Can View This Cluster",
            body: (
              <p>
                {cluster} is in your Clusters list. You can look at everything there and change nothing.
                Ask the people who run it if you need more.
              </p>
            ),
          };
    case "declined":
      return {
        icon: XCircle, tone: "bad", title: "Request Declined",
        body: (
          <>
            <p>
              The people who run {cluster} declined your request. If you expected access, talk to your
              team first.
            </p>
            {request.can_ask_again_at && (
              <Aside>You can ask again after {formatDateTime(request.can_ask_again_at)}.</Aside>
            )}
          </>
        ),
      };
    default:
      return {
        icon: Info, tone: "neutral", title: "Request Closed",
        body: <p>Your request for {cluster} is no longer open. If you still need access, ask again.</p>,
      };
  }
}

const mayAskAgain = (request: MyAccessRequest): boolean =>
  request.state === "expired" ||
  (request.state === "declined" &&
    (!request.can_ask_again_at || Date.parse(request.can_ask_again_at) <= Date.now()));

function OpenCluster({ clusterId }: { clusterId: string }) {
  return (
    <Button asChild size="sm">
      <IntentLink href={inventoryLinks.instances({ host: clusterId })}>
        Open Cluster<span className="sr-only"> {clusterId}</span>
      </IntentLink>
    </Button>
  );
}

// Titles for a request the server would not take. Its own sentence is the body, because it names
// the organization or the limit.
const REFUSAL_TITLES: Record<string, string> = {
  already_member: "Your Role Cannot Register This Cluster",
  already_has_access: "You Already Have This Cluster",
  cluster_has_no_runner: "Nobody Can Answer a Request for This Cluster",
  too_many_requests: "Request Limit Reached",
  declined_recently: "Request Declined",
};

function AlreadyRegistered({ clusterId, viewOnly }: { clusterId: string; viewOnly: boolean }) {
  const ask = useAskForAccess();
  // important: claimed synchronously. isPending reaches the button only on the next render.
  const inFlight = React.useRef(false);
  const { code, retryAt } = refusalOf(ask.error);
  const refusal = ask.error ? (code && REFUSAL_TITLES[code]) || "Could Not Send the Request" : null;

  const send = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      await ask.mutateAsync(clusterId);
    } catch {
      // Shown in place of the message, from ask.error.
    } finally {
      inFlight.current = false;
    }
  };

  const button = (label: string) => (
    <Button type="button" size="sm" onClick={() => void send()} disabled={ask.isPending}>
      {ask.isPending ? "Sending…" : label}
    </Button>
  );

  if (refusal) {
    const final = Boolean(code && REFUSAL_TITLES[code]);
    return (
      <AccessMessage
        icon={final ? Info : AlertTriangle}
        tone={final ? "neutral" : "bad"}
        title={refusal}
        announce={refusal}
        testId="cluster-access-refused"
        actions={
          code === "already_has_access" ? <OpenCluster clusterId={clusterId} /> : final ? undefined : button("Try Again")
        }
      >
        <p className="break-words">{ask.error?.message}</p>
        {retryAt && <Aside>You can ask again after {formatDateTime(retryAt)}.</Aside>}
      </AccessMessage>
    );
  }

  if (viewOnly) {
    return (
      <AccessMessage
        icon={Lock} tone="neutral" title="You Can Already View This Cluster"
        announce="offer" testId="cluster-access-already-registered"
        actions={<><OpenCluster clusterId={clusterId} />{button("Request More Access")}</>}
      >
        <p>
          <ClusterId>{clusterId}</ClusterId> is registered by another organization, which gave you View Only
          access. To change anything on it, ask them for Full Access.
        </p>
      </AccessMessage>
    );
  }

  return (
    <AccessMessage
      icon={Lock} tone="neutral" title="This Cluster Is Already Registered"
      announce="offer" testId="cluster-access-already-registered"
      actions={button("Request Access")}
    >
      <p>
        Another organization registered <ClusterId>{clusterId}</ClusterId>. If that is your team, ask for
        access. Once they approve, the cluster appears in your list and you do not need to register it.
      </p>
      <Aside>Not the cluster you meant? Check the Cluster ID in the form.</Aside>
    </AccessMessage>
  );
}

/**
 * The caller's own access requests, and the way to send one after a registration was refused.
 *
 * `refusedCluster` is the cluster whose registration was just refused. A request already open for
 * it is shown instead of offering a second one.
 */
export function MyAccessRequests({
  refusedCluster, className,
}: { refusedCluster?: string | null; className?: string }) {
  const { data } = useMyClusterAccess();
  useClusterArrival(data);
  const { dismissed, dismiss } = useDismissedRequests();

  const requests = data?.requests ?? [];
  const about = refusedCluster ? requests.find((r) => r.cluster_id === refusedCluster) : undefined;
  // An approval answers this refusal only when it came after it: the request was open on this page.
  // One from earlier leaves the refusal standing, with the way to ask for more.
  const openId = about && !SETTLED.has(about.state) ? about.id : null;
  const [followed, setFollowed] = React.useState<string | null>(null);
  React.useEffect(() => {
    if (!refusedCluster) setFollowed(null);
    else if (openId) setFollowed(openId);
  }, [refusedCluster, openId]);
  // Anything that is still an answer to "what now": open, approved since, or declined less than a day ago.
  const answered =
    about && (about.state === "approved" ? about.id === followed : !mayAskAgain(about)) ? about : undefined;
  const shown = requests.filter((r) => {
    if (r === answered) return true;
    if (r.cluster_id === refusedCluster) return false;
    return !(SETTLED.has(r.state) && dismissed.has(r.id));
  });
  const offer = refusedCluster && !answered ? refusedCluster : null;
  if (!offer && shown.length === 0) return null;

  return (
    <section aria-label="Cluster access requests" className={className}>
      <div className="space-y-3">
        {offer && (
          <AlreadyRegistered
            key={offer}
            clusterId={offer}
            viewOnly={data?.view_only_clusters.includes(offer) ?? false}
          />
        )}
        <div role="status" className="space-y-3 empty:hidden">
          {shown.map((request) => {
            const { body, ...message } = describe(request);
            return (
              <AccessMessage
                key={request.id}
                {...message}
                announce={request === answered ? `${request.id}:${request.state}` : undefined}
                testId={`cluster-access-${request.state}`}
                onDismiss={SETTLED.has(request.state) && request !== answered ? () => dismiss(request.id) : undefined}
                actions={request.state === "approved" ? <OpenCluster clusterId={request.cluster_id} /> : undefined}
              >
                {body}
              </AccessMessage>
            );
          })}
        </div>
      </div>
    </section>
  );
}
