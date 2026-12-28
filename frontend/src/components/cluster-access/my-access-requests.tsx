"use client";

import * as React from "react";
import { AlertTriangle, CheckCircle2, Clock, Info, Mail, XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useAskForAccess, useClusterArrival, useMyClusterAccess } from "@/hooks/use-cluster-access";
import type { MyAccessRequest, RefusedRegistration } from "@/lib/cluster-access";
import { cn, formatDateTime } from "@/lib/utils";
import {
  AccessMessage, Aside, ClusterId, MatchCode, OpenCluster, type AccessMessageProps,
} from "./access-message";
import { RegistrationRefused } from "./registration-refused";
import { useDismissedRequests } from "./use-dismissed-requests";

const SETTLED = new Set(["approved", "declined", "expired"]);

type Message = Pick<AccessMessageProps, "icon" | "tone" | "title"> & { body: React.ReactNode };

/** Whether the cluster's own id is still kept from the person who asked. */
const isUnnamed = (request: MyAccessRequest): boolean => request.asked_as === request.cluster_id;

/** Where a request stands, in words for the person who asked. */
function describe(request: MyAccessRequest): Message {
  const id = <ClusterId>{request.cluster_id}</ClusterId>;
  const cluster = isUnnamed(request) ? <>the server you tried to register as {id}</> : id;
  const triedAs = request.asked_as && !isUnnamed(request) && (
    <Aside>This is the server you tried to register as <ClusterId>{request.asked_as}</ClusterId>.</Aside>
  );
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
              Create one with the same address, then ask the people who run it to try again.
            </p>
          ),
        };
      }
      return {
        icon: AlertTriangle, tone: "bad", title: "Approved, but Not Finished",
        body: (
          <>
            <p>
              Your request for {cluster} was approved, but you could not be added yet. The people who
              run it can see the reason and try again.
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
              <>
                <p>
                  You are now a partner of {request.organization_name ?? "the organization that runs it"}, and{" "}
                  {cluster} is in your Clusters list.
                </p>
                {triedAs}
              </>
            ),
          }
        : {
            icon: CheckCircle2, tone: "good", title: "You Can View This Cluster",
            body: (
              <>
                <p>
                  {cluster} is in your Clusters list. You can look at everything there and change nothing.
                  Ask the people who run it if you need more.
                </p>
                {triedAs}
              </>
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
        body: (
          <p>
            Your request for {cluster} is no longer open. If you still need access,{" "}
            {isUnnamed(request) ? "register the server again and ask from there." : "ask again."}
          </p>
        ),
      };
  }
}

const mayAskAgain = (request: MyAccessRequest): boolean =>
  request.state === "expired" ||
  (request.state === "declined" &&
    (!request.can_ask_again_at || Date.parse(request.can_ask_again_at) <= Date.now()));

/** Ask once more for a cluster whose id this person knows. */
function AskAgain({ clusterId }: { clusterId: string }) {
  const ask = useAskForAccess();
  // important: claimed synchronously. isPending reaches the button only on the next render.
  const inFlight = React.useRef(false);
  const send = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      await ask.mutateAsync({ clusterId });
    } catch {
      // Shown beside the button, from ask.error.
    } finally {
      inFlight.current = false;
    }
  };
  return (
    <>
      <Button type="button" size="sm" variant="outline" onClick={() => void send()} disabled={ask.isPending}>
        {ask.isPending ? "Sending…" : <>Ask Again<span className="sr-only"> for {clusterId}</span></>}
      </Button>
      {ask.error && <p role="alert" className="w-full break-words text-sm text-destructive">{ask.error.message}</p>}
    </>
  );
}

/** One line for a screen reader when an answer arrives while the page is open. */
function useAnswerAnnouncement(requests: MyAccessRequest[]): string {
  const seen = React.useRef<Map<string, string> | null>(null);
  const [line, setLine] = React.useState("");
  React.useEffect(() => {
    const before = seen.current;
    seen.current = new Map(requests.map((r) => [r.id, r.state]));
    if (!before) return;
    const changed = requests.filter((r) => before.has(r.id) && before.get(r.id) !== r.state);
    if (changed.length > 0) setLine(changed.map((r) => `${r.cluster_id}: ${describe(r).title}`).join(". "));
  }, [requests]);
  return line;
}

function actionsFor(request: MyAccessRequest): React.ReactNode {
  if (request.state === "approved") return <OpenCluster clusterId={request.cluster_id} />;
  return mayAskAgain(request) && !isUnnamed(request) ? <AskAgain clusterId={request.cluster_id} /> : undefined;
}

const NO_REQUESTS: MyAccessRequest[] = [];

/** Whether this request asks for what the refused registration was about. */
function isAbout(request: MyAccessRequest, refused: RefusedRegistration): boolean {
  if (refused.kind === "server") return request.asked_as === refused.clusterId;
  return refused.kind === "cluster" && request.cluster_id === refused.clusterId && !isUnnamed(request);
}

/**
 * The caller's own access requests, and the way to send one after a registration was refused.
 *
 * `refused` is the registration that was just refused. A request already open for it is shown
 * instead of offering a second one.
 */
export function MyAccessRequests({
  refused, onRegisterAnyway, registering = false, className,
}: {
  refused?: RefusedRegistration | null;
  /** Sends the same registration again, for an Administrator who says it is another server. */
  onRegisterAnyway?: () => void;
  registering?: boolean;
  className?: string;
}) {
  const { data } = useMyClusterAccess();
  useClusterArrival(data);
  const { dismissed, dismiss } = useDismissedRequests();

  const requests = data?.requests ?? NO_REQUESTS;
  const announcement = useAnswerAnnouncement(requests);
  const sectionRef = React.useRef<HTMLElement>(null);
  const about = refused ? requests.find((r) => isAbout(r, refused)) : undefined;
  // An approval answers this refusal only when it came after it: the request was open on this page.
  // One from earlier leaves the refusal standing, with the way to ask for more.
  const openId = about && !SETTLED.has(about.state) ? about.id : null;
  const [followed, setFollowed] = React.useState<string | null>(null);
  React.useEffect(() => {
    if (!refused) setFollowed(null);
    else if (openId) setFollowed(openId);
  }, [refused, openId]);
  // Anything that is still an answer to "what now": open, approved since, or declined less than a day ago.
  const answered =
    about && (about.state === "approved" ? about.id === followed : !mayAskAgain(about)) ? about : undefined;
  const shown = requests.filter((r) => {
    if (r === answered) return true;
    if (r === about) return false;
    return !(SETTLED.has(r.state) && dismissed.has(r.id));
  });
  const offer = refused && !answered ? refused : null;
  const empty = !offer && shown.length === 0;

  return (
    // Stays when it is empty: the announcement needs a region that was there before, and putting the
    // last message away needs somewhere to leave the keyboard.
    <section
      ref={sectionRef}
      tabIndex={-1}
      aria-label={empty ? undefined : "Cluster access requests"}
      className={cn("focus:outline-none", !empty && className)}
    >
      <p role="status" className="sr-only">{announcement}</p>
      <div className="space-y-3">
        {offer && (
          <RegistrationRefused
            key={"clusterId" in offer ? offer.clusterId : offer.kind}
            refused={offer}
            viewOnlyClusters={data?.view_only_clusters}
            onRegisterAnyway={onRegisterAnyway}
            registering={registering}
          />
        )}
        {shown.map((request) => {
          const { body, ...message } = describe(request);
          return (
            <AccessMessage
              key={request.id}
              {...message}
              // important: by id, so it takes focus once, after the click that sent it. An answer
              // that arrives later must not pull the person out of the form.
              announce={request === answered ? request.id : undefined}
              testId={`cluster-access-${request.state}`}
              onDismiss={SETTLED.has(request.state) && request !== answered ? () => {
                sectionRef.current?.focus({ preventScroll: true });
                dismiss(request.id);
              } : undefined}
              actions={actionsFor(request)}
            >
              {body}
            </AccessMessage>
          );
        })}
      </div>
    </section>
  );
}
