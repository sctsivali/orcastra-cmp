"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useRouter, useSearchParams } from "next/navigation";
import { Cloud, Link2, Unlink } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ReadErrorState } from "@/components/ui/read-error-state";
import { LoadingLottiePage } from "@/components/loading-lottie";
import { useActorQueryScope } from "@/hooks/use-query-scope";
import { EMPTY_VALUE, formatDate } from "@/lib/utils";
import { flowApi } from "./orcastra-flow-api";

const TUNNEL_LABEL: Record<string, string> = {
  up: "Connected", down: "Disconnected", connecting: "Connecting", unknown: "Waiting for the agent",
};

const message = (err: unknown, fallback: string) => (err instanceof Error ? err.message : fallback);

export function OrcastraFlowView() {
  const { scopeKey } = useActorQueryScope();
  const query = useQuery({ queryKey: ["mini-orcastra-flow", scopeKey], queryFn: () => flowApi.status() });
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const connect = async () => {
    setBusy(true);
    setError(null);
    try {
      const { authorize_url } = await flowApi.connect(name.trim());
      window.location.assign(authorize_url);
    } catch (err) {
      setError(message(err, "The connection could not be started."));
      setBusy(false);
    }
  };

  const disconnect = async () => {
    if (!window.confirm("Disconnect this Mini from Orcastra Flow? Its public address stops working.")) return;
    setBusy(true);
    setError(null);
    try {
      await flowApi.disconnect();
      await query.refetch();
    } catch (err) {
      setError(message(err, "The Mini could not be disconnected."));
    } finally {
      setBusy(false);
    }
  };

  if (query.isLoading) return <LoadingLottiePage />;
  if (query.isError || !query.data) {
    return <ReadErrorState noun="the Orcastra Flow connection" error={query.error} onRetry={() => query.refetch()} />;
  }
  const s = query.data;
  return (
    <div className="mx-auto max-w-3xl space-y-4 p-6">
      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2"><Cloud className="h-5 w-5" /> Orcastra Flow</CardTitle>
          <CardDescription>
            The official Orcastra add-on: a public address for this Mini, SSO and logs in the cloud. The LXD
            cluster stays private; sign-in still ends here with your certificate.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          {error && <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>}
          {s.connected ? (
            <>
              <dl className="grid grid-cols-[10rem_1fr] gap-y-2 text-sm">
                <dt className="text-muted-foreground">Public address</dt>
                <dd>{s.public_url ? <a className="underline" href={s.public_url} target="_blank" rel="noreferrer">{s.public_url}</a> : EMPTY_VALUE}</dd>
                <dt className="text-muted-foreground">Tunnel</dt>
                <dd>{TUNNEL_LABEL[s.tunnel] ?? s.tunnel}</dd>
                <dt className="text-muted-foreground">Connected</dt>
                <dd>{s.connected_at ? formatDate(new Date(s.connected_at * 1000).toISOString()) : EMPTY_VALUE}{s.connected_by ? ` by ${s.connected_by}` : ""}</dd>
              </dl>
              <p className="text-sm text-muted-foreground">
                The first Administrator can only be enrolled from the local network while this Mini is connected.
              </p>
              <Button variant="destructive" onClick={disconnect} disabled={busy}>
                <Unlink className="mr-2 h-4 w-4" /> Disconnect
              </Button>
            </>
          ) : (
            <>
              <label className="block text-sm font-medium" htmlFor="flow-instance-name">Name for this Mini (optional)</label>
              <Input id="flow-instance-name" value={name} maxLength={80} onChange={(e) => setName(e.target.value)}
                     placeholder="Kantor Jakarta" />
              <Button onClick={connect} disabled={busy}>
                <Link2 className="mr-2 h-4 w-4" /> Connect to Orcastra Flow
              </Button>
              <p className="text-xs text-muted-foreground">You sign in at {s.flow_url} and come back here.</p>
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

/** /orcastra-flow/callback: Flow sends the browser back here with a one-time code. */
export function OrcastraFlowCallback() {
  return (
    <Suspense fallback={<LoadingLottiePage />}>
      <CallbackContent />
    </Suspense>
  );
}

function CallbackContent() {
  const params = useSearchParams();
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const code = params.get("code");
    const state = params.get("state");
    const refused = params.get("error");
    if (refused || !code || !state) {
      setError(refused === "access_denied" ? "The connection was cancelled at Orcastra Flow." : "Orcastra Flow sent no code back.");
      return;
    }
    flowApi.complete(code, state)
      .then(() => router.replace("/orcastra-flow"))
      .catch((err) => setError(message(err, "The connection could not be finished.")));
  }, [params, router]);

  if (!error) return <LoadingLottiePage />;
  return (
    <div className="mx-auto max-w-xl space-y-4 p-6">
      <Alert variant="destructive"><AlertDescription>{error}</AlertDescription></Alert>
      <Button variant="outline" onClick={() => router.replace("/orcastra-flow")}>Back to Orcastra Flow</Button>
    </div>
  );
}
