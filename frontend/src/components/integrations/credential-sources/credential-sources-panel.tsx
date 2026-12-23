"use client";

import { Suspense, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileKey2, FlaskConical, Pencil, Plus, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DestructiveConfirmDialog } from "@/components/ui/destructive-confirm-dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { OverflowCell } from "@/components/ui/overflow-cell";
import { OverflowText } from "@/components/ui/overflow-text";
import { ReadErrorState } from "@/components/ui/read-error-state";
import { RowActions, type RowAction } from "@/components/ui/row-actions";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { SortableTableHead } from "@/components/ui/sortable-table-head";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { TableEmptyRow, TableSubText } from "@/components/ui/table-text";
import { TableToolbar } from "@/components/ui/table-toolbar";
import { useCredentialSources } from "@/hooks/use-credential-sources";
import { useTableFilters } from "@/hooks/use-table-filters";
import { useTableSort } from "@/hooks/use-table-sort";
import { toast } from "@/hooks/use-toast";
import { credentialSourcesAPI, fieldsOf } from "@/lib/credential-sources-api";
import { FORMAT_EXAMPLE } from "@/lib/credential-source-rules";
import { reconcileMutationImpact } from "@/lib/mutation-coherence";
import { defineTable, fromSort } from "@/lib/table-filter";
import { EMPTY_VALUE, plural } from "@/lib/utils";
import type { CredentialSource } from "@/types/credential-sources";
import { CredentialSourceDialog } from "./credential-source-dialog";
import { CredentialSourceTestDialog } from "./credential-source-test-dialog";
import { KeyVaultIllustration } from "@/components/illustrations/scenes/catalog";
import { DisconnectedIllustration, NoMatchIllustration } from "@/components/illustrations/scenes/states";

const formatLabel = (source: CredentialSource) => FORMAT_EXAMPLE[source.format]?.label ?? source.format;
const readableLabel = (source: CredentialSource) => (source.enabled ? "On" : "Off");

const CREDENTIAL_SOURCES = defineTable<CredentialSource>()({
  // Its own namespace: the API key list shares this tab and must not narrow with this search.
  id: "credsources",
  searchPlaceholder: "Search sources by label, id, path or key",
  defaultSort: { field: "source", direction: "asc" },
  searchExtra: (source) => [source.id, source.description ?? "", ...source.keys],
  columns: [
    {
      field: "source",
      label: "Source",
      sort: (source) => source.label,
      search: (source) => source.label,
      filter: fromSort("text"),
    },
    {
      field: "path",
      label: "Path",
      sort: (source) => source.path,
      search: (source) => source.path,
      filter: fromSort("text"),
    },
    { field: "format", label: "Format", sort: formatLabel, facet: formatLabel },
    { field: "readable", label: "Readable", sort: readableLabel, facet: readableLabel, facetSpec: { primary: true } },
  ],
});

type Editing = { mode: "add" } | { mode: "edit"; source: CredentialSource };

/**
 * Settings > Integrations > App Credentials (Administrator): the guest files an integration key
 * with instance.credentials may read, and which keys from each. Nothing outside this list is
 * reachable through that capability, whatever a caller sends.
 */
function CredentialSourcesContent() {
  const queryClient = useQueryClient();
  const sourcesQuery = useCredentialSources();
  const [editing, setEditing] = useState<Editing | null>(null);
  const [testing, setTesting] = useState<CredentialSource | null>(null);
  const [deleting, setDeleting] = useState<CredentialSource | null>(null);
  // Held one render longer than `deleting`, so the dialog body does not blank while it closes.
  const [deleteTarget, setDeleteTarget] = useState<CredentialSource | null>(null);
  const [togglingId, setTogglingId] = useState<string | null>(null);

  const sources = useMemo(() => sourcesQuery.data?.sources ?? [], [sourcesQuery.data]);
  const filters = useTableFilters(CREDENTIAL_SOURCES, sources, { syncUrl: false });
  const { sortField, sortDirection, handleSort, sortItems } = useTableSort(
    CREDENTIAL_SOURCES.sortAccessors,
    CREDENTIAL_SOURCES.defaultSort.field,
    CREDENTIAL_SOURCES.defaultSort.direction,
  );
  const rows = sortItems(filters.filteredRows);
  const limit = sourcesQuery.data?.limit ?? 50;
  const atLimit = sources.length >= limit;

  const toggle = useMutation({
    mutationFn: (source: CredentialSource) =>
      credentialSourcesAPI.update(source.id, { ...fieldsOf(source), enabled: !source.enabled }),
    onMutate: (source) => setTogglingId(source.id),
    onSuccess: (saved) => {
      void reconcileMutationImpact(queryClient, "credentialSource.write").catch(() => undefined);
      toast({
        title: saved.enabled ? "Source turned on" : "Source turned off",
        description: saved.enabled
          ? `Integrations can read “${saved.id}” again.`
          : `Integrations calling “${saved.id}” get 404 until it is on again.`,
      });
    },
    onError: (error: Error) =>
      toast({ title: "Could not change the source", description: error.message, variant: "destructive" }),
    onSettled: () => setTogglingId(null),
  });

  const remove = useMutation({
    mutationFn: (source: CredentialSource) => credentialSourcesAPI.delete(source.id),
    onSuccess: (_answer, source) => {
      void reconcileMutationImpact(queryClient, "credentialSource.write").catch(() => undefined);
      toast({ title: "Source deleted", description: `Integrations calling “${source.id}” now get 404.` });
      setDeleting(null);
    },
  });

  const actionsFor = (source: CredentialSource): RowAction[] => [
    { id: "edit", label: "Edit", icon: Pencil, onSelect: () => setEditing({ mode: "edit", source }) },
    { id: "test", label: "Test on an Instance", icon: FlaskConical, onSelect: () => setTesting(source) },
    {
      id: "delete",
      label: "Delete",
      icon: Trash2,
      destructive: true,
      separatorBefore: true,
      onSelect: () => {
        remove.reset();
        setDeleting(source);
        setDeleteTarget(source);
      },
    },
  ];

  const addButton = (
    <Button
      size="sm"
      onClick={() => setEditing({ mode: "add" })}
      disabled={atLimit}
      aria-describedby={atLimit ? "credential-sources-limit" : undefined}
    >
      <Plus className="mr-1.5 h-4 w-4" aria-hidden="true" />
      Add Source
    </Button>
  );

  let body: React.ReactNode;
  if (sourcesQuery.isLoading) {
    body = <Skeleton className="h-32 rounded-lg" />;
  } else if (sourcesQuery.error && !sourcesQuery.data) {
    body = (
      <ReadErrorState illustration={DisconnectedIllustration} noun="credential sources" error={sourcesQuery.error} onRetry={() => void sourcesQuery.refetch()} />
    );
  } else if (sources.length === 0) {
    body = (
      <EmptyState
        icon={FileKey2}
        illustration={KeyVaultIllustration}
        title="No credential sources yet"
        description="Add the file an app image writes its first-login credentials to. Until then, keys with instance.credentials can read nothing."
        action={addButton}
      />
    );
  } else {
    body = (
      <div className="space-y-4">
        <TableToolbar filters={filters} noun="sources" />
        <Table>
          <TableHeader>
            <TableRow>
              <SortableTableHead label="Source" field="source" currentField={sortField}
                direction={sortDirection} onSort={handleSort} />
              <SortableTableHead label="Path" field="path" currentField={sortField}
                direction={sortDirection} onSort={handleSort} />
              <SortableTableHead label="Format" field="format" currentField={sortField}
                direction={sortDirection} onSort={handleSort} />
              <TableHead>Keys</TableHead>
              <SortableTableHead label="Readable" field="readable" currentField={sortField}
                direction={sortDirection} onSort={handleSort} />
              <TableHead pinned="end" className="w-12 text-right">
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.length === 0 ? (
              <TableEmptyRow
                colSpan={6}
                icon={FileKey2}
                illustration={NoMatchIllustration}
                title="No source matches the current filters"
                description={`${plural(filters.activeFilterCount, "filter")} active`}
              />
            ) : (
              rows.map((source) => (
                <TableRow key={source.id}>
                  <TableCell className="max-w-[14rem]">
                    <OverflowText value={source.label} label={`label of ${source.id}`} />
                    <TableSubText>
                      <span className="font-mono" translate="no">{source.id}</span>
                    </TableSubText>
                    {source.description && (
                      <TableSubText wrap>
                        <OverflowText value={source.description} label={`description of ${source.id}`} lines={2} />
                      </TableSubText>
                    )}
                  </TableCell>
                  <TableCell className="max-w-[18rem]" translate="no">
                    <OverflowText value={source.path} label={`path of ${source.id}`} mono />
                  </TableCell>
                  <TableCell>{formatLabel(source)}</TableCell>
                  <TableCell className="max-w-[16rem] font-mono" translate="no">
                    <OverflowCell
                      items={source.keys}
                      preview={3}
                      noun="keys"
                      ownerLabel={source.label}
                      emptyLabel={EMPTY_VALUE}
                      itemLabel="key"
                    />
                  </TableCell>
                  <TableCell>
                    <div className="flex items-center gap-2">
                      <Switch
                        checked={source.enabled}
                        disabled={togglingId === source.id}
                        onCheckedChange={() => toggle.mutate(source)}
                        aria-label={`Integrations can read ${source.label}`}
                      />
                      <span className="text-muted-foreground">{readableLabel(source)}</span>
                    </div>
                  </TableCell>
                  <TableCell pinned="end" className="text-right">
                    <RowActions triggerLabel={`Actions for ${source.label}`} actions={actionsFor(source)} />
                  </TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </div>
    );
  }

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1">
            <CardTitle className="text-lg">App Credentials</CardTitle>
            <CardDescription>
              Files inside instances where an app writes its generated credentials. An integration key
              with instance.credentials and write access to the project names a source and gets only
              its listed keys. It never sends a path, and every read is recorded without its values.
            </CardDescription>
          </div>
          {sources.length > 0 && addButton}
        </div>
        {sources.length > 0 && (
          <p id="credential-sources-limit" className="text-xs text-muted-foreground">
            {sources.length} of {limit} sources
            {atLimit && ". Delete one to add another."}
          </p>
        )}
      </CardHeader>
      <CardContent>{body}</CardContent>

      {editing && (
        <CredentialSourceDialog
          // A fresh form per source, so an edit never starts from another row's draft.
          key={editing.mode === "edit" ? editing.source.id : "add"}
          source={editing.mode === "edit" ? editing.source : null}
          onOpenChange={(open) => {
            if (!open) setEditing(null);
          }}
        />
      )}
      {testing && (
        <CredentialSourceTestDialog
          key={testing.id}
          source={testing}
          onOpenChange={(open) => {
            if (!open) setTesting(null);
          }}
        />
      )}
      <DestructiveConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => {
          if (!open && !remove.isPending) setDeleting(null);
        }}
        title="Delete Credential Source"
        description={
          deleteTarget && (
            <>
              Integrations calling <span className="font-mono" translate="no">{deleteTarget.id}</span> get
              404 from then on, so an order that waits for these credentials fails. The file inside
              the instances is not touched. To pause reads instead, turn the source off.
            </>
          )
        }
        confirmLabel="Delete Source"
        pendingLabel="Deleting…"
        pending={remove.isPending}
        onConfirm={() => {
          if (deleteTarget) remove.mutate(deleteTarget);
        }}
        error={remove.error?.message ?? null}
      />
    </Card>
  );
}

/** The boundary the filter hook requires: it reads the query string, and `next build` fails without one. */
export function CredentialSourcesPanel() {
  return (
    <Suspense fallback={<Skeleton className="h-32 rounded-lg" />}>
      <CredentialSourcesContent />
    </Suspense>
  );
}
