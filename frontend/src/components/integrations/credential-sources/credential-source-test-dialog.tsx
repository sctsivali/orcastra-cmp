"use client";

import { useMemo, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { CheckCircle2, AlertCircle, Loader2 } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { DialogSubmitError } from "@/components/ui/dialog-submit-error";
import { Label } from "@/components/ui/label";
import { SearchableSelect, type SearchableSelectOption } from "@/components/ui/searchable-select";
import { useInstances, useProjects } from "@/hooks/use-lxd";
import { useNodePickerOptions } from "@/hooks/use-node-picker-options";
import { credentialSourcesAPI } from "@/lib/credential-sources-api";
import type { CredentialSource, CredentialSourceTestResult } from "@/types/credential-sources";

function KeyList({ label, keys, tone }: { label: string; keys: string[]; tone: "found" | "missing" }) {
  if (keys.length === 0) return null;
  return (
    <div className="space-y-1">
      <p className="text-xs text-muted-foreground">{label}</p>
      <ul className="flex flex-wrap gap-x-3 gap-y-1 text-sm" aria-label={label}>
        {keys.map((key) => (
          <li key={key} className="flex items-center gap-1 font-mono" translate="no">
            {tone === "found" ? (
              <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-status-online" aria-hidden="true" />
            ) : (
              <AlertCircle className="h-3.5 w-3.5 shrink-0 text-status-pending" aria-hidden="true" />
            )}
            {key}
          </li>
        ))}
      </ul>
    </div>
  );
}

const VERDICT = {
  ready: { label: "Ready", tone: "positive" },
  // Clears once the app writes its file.
  not_ready: { label: "Not Ready Yet", tone: "caution" },
  // Needs the source or the guest fixed.
  unreadable: { label: "Unreadable", tone: "negative" },
} as const satisfies Record<CredentialSourceTestResult["state"], { label: string; tone: "positive" | "caution" | "negative" }>;

function TestVerdict({ result }: { result: CredentialSourceTestResult }) {
  const verdict = VERDICT[result.state];
  return (
    <div className="space-y-3 rounded-md border p-3" role="status" aria-live="polite">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={verdict.tone}>{verdict.label}</Badge>
        {result.reason && <span className="font-mono text-xs text-muted-foreground">{result.reason}</span>}
      </div>
      <p className="text-sm">{result.message}</p>
      <KeyList label="Found" keys={result.found_keys} tone="found" />
      <KeyList label="Missing" keys={result.missing_keys} tone="missing" />
      <p className="text-xs text-muted-foreground">
        Values are never shown here. Only an integration key with instance.credentials receives them.
      </p>
    </div>
  );
}

interface CredentialSourceTestDialogProps {
  source: CredentialSource;
  onOpenChange: (open: boolean) => void;
}

/**
 * Read a source on one instance and say whether an integration would get every key: the way to
 * find a wrong path or key name before a customer's order does. The answer carries key names only.
 */
export function CredentialSourceTestDialog({ source, onOpenChange }: CredentialSourceTestDialogProps) {
  const [cluster, setCluster] = useState("");
  const [project, setProject] = useState("default");
  const [instance, setInstance] = useState("");

  const clusters = useNodePickerOptions({ disableUnreachable: true });
  const projects = useProjects(cluster, { enabled: Boolean(cluster) });
  const instances = useInstances(cluster || undefined, { project, enabled: Boolean(cluster && project) });

  const projectOptions: SearchableSelectOption[] = useMemo(
    () => (projects.data?.projects ?? []).map((item) => ({ value: item.name, label: item.name })),
    [projects.data],
  );
  const instanceOptions: SearchableSelectOption[] = useMemo(
    () =>
      (instances.data?.vms ?? [])
        .filter((vm) => (vm.project ?? "default") === project)
        .map((vm) => ({
          value: vm.name,
          label: vm.name,
          sublabel: vm.status,
        })),
    [instances.data, project],
  );

  const mutation = useMutation({
    mutationFn: () => credentialSourcesAPI.test(source.id, { cluster_id: cluster, project, instance }),
  });

  const ready = Boolean(cluster && project && instance) && !mutation.isPending;
  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    mutation.mutate();
  };

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg max-h-[calc(100dvh-2rem)] flex flex-col overflow-hidden">
        <DialogHeader className="shrink-0">
          <DialogTitle>Test Credential Source</DialogTitle>
          <DialogDescription>
            Reads <span className="font-mono" translate="no">{source.path}</span> on one instance
            and reports which of its {source.keys.length === 1 ? "key" : `${source.keys.length} keys`} an
            integration would get. Works while the source is off.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex min-h-0 flex-1 flex-col">
          <DialogBody className="-mr-2 pr-2">
            <div className="grid gap-4 py-4">
              <div className="space-y-2">
                <Label htmlFor="cs-test-cluster">Cluster</Label>
                <SearchableSelect
                  id="cs-test-cluster"
                  options={clusters.options}
                  value={cluster}
                  onValueChange={(value) => {
                    setCluster(value);
                    setProject("default");
                    setInstance("");
                    mutation.reset();
                  }}
                  placeholder={clusters.isLoading ? "Loading clusters…" : "Select a cluster"}
                  searchPlaceholder="Search clusters…"
                  emptyText="No cluster available"
                />
              </div>
              <div className="grid gap-4 sm:grid-cols-2">
                <div className="space-y-2 min-w-0">
                  <Label htmlFor="cs-test-project">Project</Label>
                  <SearchableSelect
                    id="cs-test-project"
                    options={projectOptions.length ? projectOptions : [{ value: "default", label: "default" }]}
                    value={project}
                    onValueChange={(value) => {
                      setProject(value);
                      setInstance("");
                      mutation.reset();
                    }}
                    disabled={!cluster}
                    // Arrives after the cluster is picked; an open list must show it when it lands.
                    freezeOptionsWhileOpen={false}
                    placeholder={projects.isLoading ? "Loading projects…" : "Select a project"}
                    searchPlaceholder="Search projects…"
                    emptyText="No project"
                  />
                </div>
                <div className="space-y-2 min-w-0">
                  <Label htmlFor="cs-test-instance">Instance</Label>
                  <SearchableSelect
                    id="cs-test-instance"
                    options={instanceOptions}
                    value={instance}
                    onValueChange={(value) => {
                      setInstance(value);
                      mutation.reset();
                    }}
                    disabled={!cluster || !project}
                    freezeOptionsWhileOpen={false}
                    placeholder={instances.isLoading ? "Loading instances…" : "Select an instance"}
                    searchPlaceholder="Search instances…"
                    emptyText={
                      instances.isError
                        ? "Could not list instances"
                        : instances.isLoading
                          ? "Loading instances…"
                          : "No instance in this project"
                    }
                    ariaInvalid={instances.isError}
                  />
                </div>
              </div>
              {mutation.data && <TestVerdict result={mutation.data} />}
            </div>
          </DialogBody>
          <DialogSubmitError message={mutation.error?.message ?? null} title="Could not test the source" />
          <DialogFooter className="shrink-0 pt-4">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Close
            </Button>
            <Button type="submit" disabled={!ready}>
              {mutation.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />}
              {mutation.isPending ? "Reading…" : mutation.data ? "Test Again" : "Run Test"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
