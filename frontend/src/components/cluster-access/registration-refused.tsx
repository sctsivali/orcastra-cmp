"use client";

import * as React from "react";
import { AlertTriangle, CheckCircle2, Info, Lock } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useAskForAccess } from "@/hooks/use-cluster-access";
import { refusalOf, type RefusedRegistration, type SameServer } from "@/lib/cluster-access";
import { formatDateTime } from "@/lib/utils";
import { AccessMessage, Aside, ClusterId, OpenCluster } from "./access-message";

// Titles for a request the server would not take. Its own sentence is the body, because it names
// the organization or the limit.
const REFUSAL_TITLES: Record<string, string> = {
  already_member: "Your Role Cannot Register This Cluster",
  already_has_access: "You Already Have This Cluster",
  cluster_has_no_runner: "Nobody Can Answer a Request for This Cluster",
  too_many_requests: "Request Limit Reached",
  declined_recently: "Request Declined",
  server_already_registered: "An Administrator Has to Check This Server",
};

type Askable = Extract<RefusedRegistration, { kind: "cluster" | "server" }>;

/** The refusal, with the way to ask whoever registered it. */
function AskForAccess({ refused, viewOnly }: { refused: Askable; viewOnly: boolean }) {
  const { clusterId } = refused;
  const ask = useAskForAccess();
  // important: claimed synchronously. isPending reaches the button only on the next render.
  const inFlight = React.useRef(false);
  // Kept while Try Again runs: the mutation forgets its error at once, and the first offer would
  // flash in between.
  const [failed, setFailed] = React.useState<{ error: Error; attempt: number } | null>(null);
  const { code, retryAt } = refusalOf(failed?.error);
  const refusal = failed ? (code && REFUSAL_TITLES[code]) || "Could Not Send the Request" : null;

  const send = async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      await ask.mutateAsync({ clusterId, endpoint: refused.kind === "server" ? refused.endpoint : undefined });
      setFailed(null);
    } catch (cause) {
      const error = cause instanceof Error ? cause : new Error("Try again.");
      setFailed((before) => ({ error, attempt: (before?.attempt ?? 0) + 1 }));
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
    // The typed id opens nothing when the server is registered under another one.
    const opens = code === "already_has_access" && refused.kind === "cluster";
    return (
      <AccessMessage
        icon={final ? Info : AlertTriangle}
        tone={final ? "neutral" : "bad"}
        title={refusal}
        announce={`${refusal}:${failed?.attempt}`}
        testId="cluster-access-refused"
        actions={opens ? <OpenCluster clusterId={clusterId} /> : final ? undefined : button("Try Again")}
      >
        <p className="break-words">{failed?.error.message}</p>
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

  if (refused.kind === "server") {
    return (
      <AccessMessage
        icon={Lock} tone="neutral" title="This Server Is Already Registered"
        announce="offer" testId="cluster-access-already-registered"
        actions={button("Request Access")}
      >
        <p>
          Another organization registered this server under a different Cluster ID. If that is your team,
          ask for access. Once they approve, the cluster appears in your list and you do not need to
          register it.
        </p>
        <Aside>
          Not the server you meant? Check the endpoint in the form. If this machine is a copy of another
          one, an Administrator can register it.
        </Aside>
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

/** For an Administrator: which cluster it looks like, and the way to register it all the same. */
function ConfirmAnotherServer({
  clusterId, endpoint, sameAs, onRegisterAnyway, registering,
}: { clusterId: string; endpoint: string; sameAs: SameServer[]; onRegisterAnyway?: () => void; registering: boolean }) {
  return (
    <AccessMessage
      icon={AlertTriangle} tone="waiting" title="This Server Looks Already Registered"
      announce="offer" testId="cluster-access-same-server"
      actions={
        <>
          <OpenCluster clusterId={sameAs[0].cluster_id} />
          <Button type="button" size="sm" variant="outline" onClick={onRegisterAnyway} disabled={registering}>
            {registering ? "Registering…" : <>Register Anyway<span className="sr-only"> as {clusterId}</span></>}
          </Button>
        </>
      }
    >
      <p>
        You are registering <ClusterId>{endpoint}</ClusterId> as <ClusterId>{clusterId}</ClusterId>.
      </p>
      {sameAs.map(({ cluster_id, by, trusted }) => (
        <p key={cluster_id}>
          {by === "address" ? "It has the same address as " : "It presents the same certificate as "}
          <ClusterId>{cluster_id}</ClusterId>.
          {!trusted && " The server never trusted that registration, so it may belong to someone else."}
        </p>
      ))}
      <Aside>
        Register it only if it is a different server, such as a copy of that machine. Otherwise the same
        instances are listed twice.
      </Aside>
    </AccessMessage>
  );
}

/** Why a registration was refused, and the next step for the person who tried. */
export function RegistrationRefused({
  refused, viewOnlyClusters, onRegisterAnyway, registering,
}: {
  refused: RefusedRegistration;
  viewOnlyClusters?: string[];
  onRegisterAnyway?: () => void;
  registering: boolean;
}) {
  if (refused.kind === "confirm") {
    return (
      <ConfirmAnotherServer
        clusterId={refused.clusterId} endpoint={refused.endpoint} sameAs={refused.sameAs}
        onRegisterAnyway={onRegisterAnyway} registering={registering}
      />
    );
  }
  if (refused.kind === "unconfirmed") {
    return (
      <AccessMessage
        icon={Lock} tone="neutral" title="This Server Is Already Registered"
        announce="offer" testId="cluster-access-unconfirmed"
      >
        <p>
          Someone else registered this server under a different Cluster ID, but the server never trusted
          that registration. If this is your server, ask an Administrator to remove it. Then you can
          register the server here.
        </p>
        <Aside>Not the server you meant? Check the endpoint in the form.</Aside>
      </AccessMessage>
    );
  }
  if (refused.kind === "held") {
    return (
      <AccessMessage
        icon={CheckCircle2} tone="good" title="You Already Have This Server"
        announce="offer" testId="cluster-access-held"
        actions={<OpenCluster clusterId={refused.clusterId} />}
      >
        <p>
          It is registered as <ClusterId>{refused.clusterId}</ClusterId>, which is in your Clusters list.
          You do not need to register it again.
        </p>
      </AccessMessage>
    );
  }
  return (
    <AskForAccess
      refused={refused}
      viewOnly={refused.kind === "cluster" && (viewOnlyClusters?.includes(refused.clusterId) ?? false)}
    />
  );
}
