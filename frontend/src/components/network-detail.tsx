"use client";

import * as React from "react";
import { useNavigationProgress } from "@/components/navigation/navigation-progress";
import { DataTablePagination } from "@/components/ui/data-table-pagination";
import { PANEL_PAGE_SIZE } from "@/lib/pagination";
import { IntentLink as Link } from "@/components/navigation/route-intent";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { EmptyState } from "@/components/ui/empty-state";
import { Button } from "@/components/ui/button";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { LoadingLottiePage } from "@/components/loading-lottie";
import { useToast } from "@/hooks/use-toast";
import { useByteFormat } from "@/hooks/use-byte-format";
import {
  useNetwork,
  useNetworkState,
  isWriteOutcomeUnknown,
  useDeleteNetwork,
} from "@/hooks/use-lxd";
import { useReadOnlyMode } from "@/hooks/use-read-only-mode";
import { useViewOnlyClusters } from "@/hooks/use-cluster-access";
import { usePermissions } from "@/hooks/use-permissions";
import { Role } from "@/types/rbac";
import { NetworkInfo } from "@/types/api";
import { EMPTY_VALUE, formatLabel } from "@/lib/utils";
import { NodeLink } from "@/components/ui/node-link";
import type { ByteFormat } from "@/lib/byte-format";
import { networkStatusDisplay } from "@/lib/resource-status";
import { AlertTriangle, Network, Box, Layers, Trash2, Loader2 } from "lucide-react";
import { DisconnectedIllustration } from "@/components/illustrations/scenes/states";

interface NetworkDetailProps {
  name: string;
  host: string;
  /** The LXD project holding this network. Omit for the default project. */
  project?: string;
}

interface UsedByRef {
  kind: string; // "instances" | "profiles" | ...
  name: string;
  project?: string;
}

/** Branches drawn on the trunk at once. Ten is already a tall diagram. */
const TOPOLOGY_PAGE_SIZE = PANEL_PAGE_SIZE;

function parseUsedBy(url: string): UsedByRef {
  const [path, query] = url.split("?");
  const parts = path.split("/").filter(Boolean); // ["1.0","instances","name"]
  const kind = parts[1] || "";
  const name = decodeURIComponent(parts[parts.length - 1] || "");
  const project =
    new URLSearchParams(query || "").get("project") || undefined;
  return { kind, name, project };
}

/** Wrap the shared formatBytes so RX/TX render the empty value when absent. */
function formatCounter(fmt: ByteFormat, bytes?: number): string | null {
  if (bytes == null || Number.isNaN(bytes)) return null;
  return fmt.formatBytes(bytes);
}

/** "IPv4 on, IPv6 off", from the keys the network sets. */
function addressSwitches(config: Record<string, string>, key: "nat" | "dhcp"): string {
  const stated = (["4", "6"] as const).flatMap((version) => {
    const value = config[`ipv${version}.${key}`];
    return value ? [`IPv${version} ${/^(true|1|yes|on)$/i.test(value) ? "on" : "off"}`] : [];
  });
  return stated.join(", ") || EMPTY_VALUE;
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-1 sm:grid-cols-[180px_1fr] gap-1 sm:gap-4 py-2 border-b last:border-b-0">
      <div className="text-sm text-muted-foreground">{label}</div>
      <div className="text-sm">{children}</div>
    </div>
  );
}

export function NetworkDetail({ name, host, project }: NetworkDetailProps) {
  // navigate() instead of a bare push, so the leaving transition raises the global
  // progress bar. These hops follow a mutation and are slow.
  const { navigate } = useNavigationProgress();
  const { toast } = useToast();
  const fmt = useByteFormat();
  const [topologyPage, setTopologyPage] = React.useState(1);
  const { data, isLoading, error } = useNetwork(name, host, project);
  const network = data as NetworkInfo | undefined;
  const { data: stateData } = useNetworkState(name, host, project);
  const deleteNetwork = useDeleteNetwork();
  const { isReadOnly } = useReadOnlyMode();
  const { viewOnlyReason } = useViewOnlyClusters();
  const { hasRole } = usePermissions();
  const canDelete = hasRole(Role.PARTNER) && !isReadOnly && !viewOnlyReason(host);

  if (isLoading) return <LoadingLottiePage />;

  if (error || !network) {
    return (
      <div className="space-y-4">
        <Link href="/inventory/networks" className="text-sm text-primary hover:underline">
          &larr; Back to Networks
        </Link>
        <Card role="alert">
          <CardContent className="pt-6">
            <EmptyState
              icon={AlertTriangle}
              illustration={DisconnectedIllustration}
              title={`Failed to load network "${name}"`}
              // The reason tells a slow or unreachable cluster (504, 503) from a network that is gone.
              description={error instanceof Error && error.message ? error.message : `${host} did not return it.`}
            />
          </CardContent>
        </Card>
      </div>
    );
  }

  // LXD refuses to delete unmanaged networks (a physical NIC, `lo`, ...), so no
  // Delete button is offered for them.
  const canDeleteThis = canDelete && network.managed;

  const config: Record<string, string> = network.config || {};
  const refs = (network.used_by || []).map(parseUsedBy);
  const instances = refs.filter((r) => r.kind === "instances");
  const profiles = refs.filter((r) => r.kind === "profiles");
  const others = refs.filter(
    (r) => r.kind !== "instances" && r.kind !== "profiles",
  );

  // One branch per entry in used_by, which on a default bridge is every attached instance, so
  // the branches are paged and the total moves onto the card title.
  const branches = [...instances, ...profiles, ...others];
  const branchPages = Math.max(1, Math.ceil(branches.length / TOPOLOGY_PAGE_SIZE));
  const branchPage = Math.min(topologyPage, branchPages);
  const pagedBranches = branches.slice(
    (branchPage - 1) * TOPOLOGY_PAGE_SIZE,
    branchPage * TOPOLOGY_PAGE_SIZE,
  );

  const state = (stateData as any)?.state;
  const counters = state?.counters || {};
  const rx = formatCounter(fmt, counters.bytes_received);
  const tx = formatCounter(fmt, counters.bytes_sent);

  const handleDelete = async () => {
    try {
      // important: with the project. Without it the delete addresses the default project,
      // where this network either does not exist or is a different one with the same name.
      await deleteNetwork.mutateAsync({ name, host, project });
      toast({ title: "Network deleted", description: `"${name}" was deleted.` });
      navigate("/inventory/networks");
    } catch (e) {
      if (isWriteOutcomeUnknown(e)) {
        toast({
          title: "Still deleting network",
          description: `"${name}" is taking longer than usual on ${host}. It leaves the list when the delete finishes.`,
        });
        navigate("/inventory/networks");
        return;
      }
      toast({
        title: "Could not delete network",
        description: e instanceof Error ? e.message : String(e),
        variant: "destructive",
      });
    }
  };

  const refBadge = (r: UsedByRef, icon: React.ReactNode) => (
    <Badge
      key={`${r.kind}-${r.project || ""}-${r.name}`}
      variant="secondary"
      className="gap-1 font-normal"
    >
      {icon}
      {r.name}
    </Badge>
  );

  return (
    <div className="space-y-6 animate-fade-in">
      <div className="flex items-center justify-between">
        <div className="text-2xl font-bold flex items-center gap-2">
          <Link href="/inventory/networks" className="text-primary hover:underline">
            Networks
          </Link>
          <span className="text-muted-foreground">/</span>
          <span>{network.name}</span>
        </div>
        {canDeleteThis && (
          <AlertDialog>
            <AlertDialogTrigger asChild>
              <Button variant="destructive" size="sm">
                <Trash2 className="h-4 w-4 mr-2" />
                Delete network
              </Button>
            </AlertDialogTrigger>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>Delete Network &quot;{network.name}&quot;?</AlertDialogTitle>
                <AlertDialogDescription>
                  This permanently deletes the network on {host}. Networks that are
                  still in use by instances or profiles cannot be deleted.
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>Cancel</AlertDialogCancel>
                <AlertDialogAction
                  onClick={handleDelete}
                  className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
                >
                  {deleteNetwork.isPending && (
                    <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                  )}
                  Delete
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        )}
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Connections ({refs.length})</CardTitle>
        </CardHeader>
        <CardContent>
          {refs.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              This network is not used by any instance or profile.
            </p>
          ) : (
            <div className="flex items-center overflow-x-auto py-2">
              <Badge variant="outline" className="gap-1 shrink-0">
                <Network className="h-3.5 w-3.5" />
                {network.name}
              </Badge>
              {/* Horizontal line from the network to the trunk. */}
              <div className="h-px w-6 bg-border shrink-0" />
              <div className="flex flex-col">
                {pagedBranches.map((r, i, arr) => {
                  const isFirst = i === 0;
                  const isLast = i === arr.length - 1;
                  const icon =
                    r.kind === "instances" ? (
                      <Box className="h-3.5 w-3.5" />
                    ) : r.kind === "profiles" ? (
                      <Layers className="h-3.5 w-3.5" />
                    ) : (
                      <Network className="h-3.5 w-3.5" />
                    );
                  return (
                    <div
                      key={`${r.kind}-${r.project || ""}-${r.name}`}
                      className="flex items-center h-9"
                    >
                      {/* Connector cell: vertical trunk plus horizontal branch. */}
                      <div className="relative w-6 self-stretch shrink-0">
                        {arr.length > 1 && (
                          <span
                            className="absolute left-0 w-px bg-border"
                            style={{
                              top: isFirst ? "50%" : 0,
                              bottom: isLast ? "50%" : 0,
                            }}
                          />
                        )}
                        <span className="absolute left-0 top-1/2 h-px w-6 bg-border" />
                      </div>
                      <Badge
                        variant="secondary"
                        className="gap-1 font-normal shrink-0"
                      >
                        {icon}
                        {r.name}
                      </Badge>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
          {/* Absent instead of disabled when the whole topology fits. */}
          {branchPages > 1 && (
            <div className="mt-3">
              <DataTablePagination
                variant="compact"
                label={`connections on ${network.name}`}
                currentPage={branchPage}
                totalPages={branchPages}
                onPageChange={setTopologyPage}
              />
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>General</CardTitle>
        </CardHeader>
        <CardContent className="py-0">
          <Field label="Type">
            {formatLabel(network.type)}
          </Field>
          <Field label="Cluster"><NodeLink clusterId={host} /></Field>
          <Field label="Project">{network.project || project || "default"}</Field>
          <Field label="Description">{network.description || EMPTY_VALUE}</Field>
          <Field label="ACLs">{config["security.acls"] || EMPTY_VALUE}</Field>
          <Field label="IPv4 Address">{config["ipv4.address"] || EMPTY_VALUE}</Field>
          <Field label="IPv6 Address">{config["ipv6.address"] || EMPTY_VALUE}</Field>
          {/* Only what the config states: an unset key has a default that differs per network type. */}
          <Field label="NAT">{addressSwitches(config, "nat")}</Field>
          <Field label="DHCP">{addressSwitches(config, "dhcp")}</Field>
          <Field label="MTU">{config["bridge.mtu"] || config["mtu"] || state?.mtu || EMPTY_VALUE}</Field>
          <Field label="RX">
            {rx != null
              ? `${rx} (${counters.packets_received ?? 0} packets)`
              : EMPTY_VALUE}
          </Field>
          <Field label="TX">
            {tx != null
              ? `${tx} (${counters.packets_sent ?? 0} packets)`
              : EMPTY_VALUE}
          </Field>
          <Field label="Status">
            {network.status ? networkStatusDisplay(network.status).label : EMPTY_VALUE}
          </Field>
          <Field label="Managed">{network.managed ? "Yes" : "No"}</Field>
          <Field label="Used by Profiles">
            {profiles.length === 0 ? (
              "-"
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {profiles.map((r) =>
                  refBadge(r, <Layers className="h-3.5 w-3.5" />),
                )}
              </div>
            )}
          </Field>
        </CardContent>
      </Card>
    </div>
  );
}
