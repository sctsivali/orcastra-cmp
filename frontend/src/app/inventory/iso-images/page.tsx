"use client";

import type { StorageVolumeInfo } from "@/types/api";

import { listReadAt } from "@/lib/api";
import { Suspense, useMemo, useRef, useState } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { RefreshButton } from "@/components/ui/refresh-button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow } from "@/components/ui/table";
import { EMPTY_VALUE, TableEmptyRow } from "@/components/ui/table-text";
import { DataTablePagination } from "@/components/ui/data-table-pagination";
import { SortableTableHead } from "@/components/ui/sortable-table-head";
import { LoadingLottiePage } from "@/components/loading-lottie";
import { IsoUploadDialog } from "@/components/iso-upload-dialog";
import { isWriteOutcomeUnknown, useDeleteStorageVolume, useStorageVolumes } from "@/hooks/use-lxd";
import { UnreachableNodesBanner, reachabilityOf } from "@/components/ui/unreachable-nodes-banner";
import { useTableSort } from "@/hooks/use-table-sort";
import { usePermissions } from "@/hooks/use-permissions";
import { useReadOnlyMode } from "@/hooks/use-read-only-mode";
import { useViewOnlyClusters } from "@/hooks/use-cluster-access";
import { Role } from "@/types/rbac";
import { UploadCloud, Disc, Rocket, Trash2 } from "lucide-react";
import { RowActions, type RowAction } from "@/components/ui/row-actions";
import { DestructiveConfirmDialog } from "@/components/ui/destructive-confirm-dialog";
import { useNavigationProgress } from "@/components/navigation/navigation-progress";
import { useToast } from "@/hooks/use-toast";
import { buildCreateInstanceHref } from "@/components/instance-create/prefill";
import { TableToolbar } from "@/components/ui/table-toolbar";
import { useTableFilters } from "@/hooks/use-table-filters";
import { defineTable, fromSort } from "@/lib/table-filter";
import { projectsFromUsedBy, referencesFromUsedBy } from "@/lib/used-by";
import {
  ProjectsCell,
  UsedByCell,
  UsedByDialog,
  useUsedByDialog,
  type UsedBySubject,
} from "@/components/used-by";
import { PageReadError } from "@/components/ui/read-error-state";
import { useRowFocus } from "@/hooks/use-row-focus";
import { requestRowFocus } from "@/lib/row-focus";
import { RowFocusNotice } from "@/components/ui/row-focus-notice";
import { NodeLink } from "@/components/ui/node-link";
import { IsoImagesIllustration } from "@/components/illustrations/scenes/onboarding";
import { NoMatchIllustration } from "@/components/illustrations/scenes/states";

/** One key for a row and for the upload dialog's report of what it wrote. */
const isoRowKey = (v: { node?: string | null; project?: string | null; pool?: string | null; name: string }) =>
  `${v.node ?? ""}/${v.project || "default"}/${v.pool ?? ""}/${v.name}`;

const ISOS = defineTable<any>()({
  searchPlaceholder: "Search ISO images",
  defaultSort: { field: "name", direction: "asc" },
  columns: [
    { field: "name", label: "Name", sort: (i) => i.name, search: (i) => i.name, filter: fromSort("text") },
    {
      field: "pool",
      label: "Pool",
      sort: (i) => i.pool,
      search: (i) => i.pool,
      facet: (i) => i.pool,
      facetSpec: { primary: true } },
    {
      field: "node",
      label: "Cluster",
      sort: (i) => i.node,
      search: (i) => i.node,
      facet: (i) => i.node,
      facetSpec: { role: "node", primary: true } },
    { field: "used_by", label: "Used By", sort: (i) => i.used_by?.length ?? 0, filter: fromSort("number", { unit: "count", presets: [{ label: "None", min: null, max: 0 }, { label: "Any", min: 1, max: null }] }) },
    {
      field: "project",
      label: "Project",
      // The project that HOLDS the image; `projects` below answers who consumes it.
      sort: (i) => i.project ?? "",
      facet: (i) => i.project ?? "",
      facetSpec: { role: "project", primary: true },
    },
    {
      // filter-coverage: this is not the project dimension. It answers which projects
      // CONSUME the image, derived from used_by; the "project" column above answers which
      // one holds it and carries the project role.
      field: "projects",
      label: "Used By Projects",
      // Same shape as the storage-volumes column.
      sort: (i) => projectsFromUsedBy(i.used_by).length,
      facet: (i) => projectsFromUsedBy(i.used_by),
      facetSpec: { emptyLabel: "(no project)" },
    },
    {
      field: "usage",
      label: "Usage",
      facet: (i) => (i.used_by?.length ? "In use" : "Unused"),
      facetSpec: {},
    },
  ] });

function IsoImagesContent() {
  const { data, isLoading, refetch, refreshNow, dataUpdatedAt, isError, error } = useStorageVolumes();
  const allVolumes = (data as any)?.volumes || [];
  // The ISO list is the volume list filtered, so a cluster the volume read lost is a
  // cluster whose ISOs are missing here too. Without the banner the page would say "No ISO
  // images yet" for a cluster that holds some.
  const reach = reachabilityOf(data);
  // ISOs are custom storage volumes with content-type "iso".
  const isos = useMemo(
    () => allVolumes.filter((v: any) => v.content_type === "iso"),
    [allVolumes],
  );

  const { hasRole } = usePermissions();
  const { isReadOnly } = useReadOnlyMode();
  const { viewOnlyReason } = useViewOnlyClusters();
  const canUpload = hasRole(Role.PARTNER);
  // The same gate as upload, and the same gate the DELETE endpoint applies. A tenant gets no
  // actions column at all rather than a column of reasons it cannot act.
  const canManage = canUpload;

  const { navigate } = useNavigationProgress();
  const { toast } = useToast();
  const deleteVolume = useDeleteStorageVolume();

  const [currentPage, setCurrentPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);
  const [uploadOpen, setUploadOpen] = useState(false);
  // The upload dialog stays open on "Done." so the operator can read the outcome. The focus is
  // raised when it closes, or the mark would play behind the dialog and be gone by the time
  // the list is visible.
  const uploaded = useRef<{ node: string; project: string; pool: string; name: string } | null>(null);
  const closeUpload = (open: boolean) => {
    setUploadOpen(open);
    if (open || !uploaded.current) return;
    const volume = uploaded.current;
    uploaded.current = null;
    requestRowFocus("iso-images", isoRowKey(volume), volume.name);
    void refetch();
  };
  const [deleteTarget, setDeleteTarget] = useState<StorageVolumeInfo | null>(null);
  // Held one render longer than deleteTarget so the dialog keeps its heading through Radix's
  // exit fade instead of blanking mid-sentence.
  const [deleteDisplay, setDeleteDisplay] = useState<StorageVolumeInfo | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const resetPage = () => setCurrentPage(1);

  // Derived from the rows, like the other used_by pages. A pinned role is exempt from the
  // two-value threshold, so without this gate the Cluster control would render on a scope with
  // no node and offer nothing but the empty bucket.
  const nodes = useMemo(
    () => Array.from(new Set(isos.map((i: any) => i.node).filter(Boolean))).sort(),
    [isos],
  );

  // Header, cell and the empty row's width move together; a mismatch renders a short row.
  const columnCount = 5 + (nodes.length > 0 ? 1 : 0) + (canManage ? 1 : 0);

  const availableFields = useMemo(
    () =>
      nodes.length > 0
        ? ISOS.facetFields
        : ISOS.facetFields.filter((f) => f !== "node"),
    [nodes.length],
  );

  // One dialog for the page, opened from either cell. See components/used-by.
  const usedBy = useUsedByDialog();

  const filters = useTableFilters(ISOS, isos as any[], {
    onFilterChange: resetPage,
    availableFields,
  });

  const { sortField, sortDirection, handleSort, sortItems } = useTableSort(
    ISOS.sortAccessors,
    ISOS.defaultSort.field,
    ISOS.defaultSort.direction,
    resetPage,
  );

  const sorted = useMemo(() => sortItems(filters.filteredRows), [filters.filteredRows, sortItems]);
  const focus = useRowFocus({
    list: "iso-images",
    rows: isos,
    orderedRows: sorted,
    keyOf: isoRowKey,
    pageSize,
    setPage: setCurrentPage,
    dataUpdatedAt,
    clearFilters: filters.clearAll,
  });
  const totalPages = Math.ceil(sorted.length / pageSize);
  const paginated = sorted.slice(
    (currentPage - 1) * pageSize,
    currentPage * pageSize,
  );

  const attachedTo = (volume: StorageVolumeInfo): string[] =>
    referencesFromUsedBy(volume.used_by)
      .map((reference) => reference.instance || reference.name || reference.raw)
      .filter((name): name is string => !!name);

  const closeDelete = () => {
    setDeleteTarget(null);
    setDeleteError(null);
  };

  const confirmDelete = async () => {
    if (!deleteTarget?.node) return;
    setDeleteError(null);
    try {
      await deleteVolume.mutateAsync({
        // An ISO is a custom volume with content_type "iso", so the endpoint is the generic one.
        type: "custom",
        name: deleteTarget.name,
        pool: deleteTarget.pool,
        host: deleteTarget.node,
        // The row's own project and member: an ISO outside `default` or on one member of a
        // per-member pool is not the one the bare name addresses.
        project: deleteTarget.project,
        location: deleteTarget.location,
      });
      toast({
        title: "ISO deleted",
        description: `${deleteTarget.name} removed from ${deleteTarget.pool} on ${deleteTarget.node}.`,
      });
      closeDelete();
      refetch();
    } catch (err) {
      if (isWriteOutcomeUnknown(err)) {
        toast({
          title: "Still deleting ISO",
          description: `${deleteTarget.node} has not confirmed it yet. ${deleteTarget.name} leaves the list once the delete goes through.`,
        });
        closeDelete();
        return;
      }
      // Stay open and say why. Closing on failure loses both the message and the row it was
      // about, and the message here is the actionable half: which instance to detach first.
      setDeleteError(err instanceof Error ? err.message : "Could not delete the ISO");
    }
  };

  const actionsFor = (volume: StorageVolumeInfo): RowAction[] => {
    // Every row the API returns carries its node, but the type allows none and both actions
    // address a specific cluster, so a nodeless row gets no menu at all.
    const node = volume.node;
    if (!node) return [];

    const attached = attachedTo(volume);
    const readOnlyReason =
      viewOnlyReason(node) ?? (isReadOnly ? "Disabled in read-only mode" : undefined);
    return [
      {
        id: "create-vm",
        label: "Create VM",
        icon: Rocket,
        unavailableReason: readOnlyReason,
        onSelect: () =>
          navigate(
            buildCreateInstanceHref({
              node,
              // ISO boot needs an empty root disk to install onto, which only a VM has.
              type: "vm",
              source: "iso",
              iso: volume.name,
              pool: volume.pool,
            }),
          ),
      },
      {
        id: "delete-iso",
        label: "Delete ISO",
        icon: Trash2,
        destructive: true,
        separatorBefore: true,
        // Unlike an image, there is no force. LXD cannot remove an attached volume, so an
        // enabled item here would only lead to a refusal one click later.
        unavailableReason:
          readOnlyReason ??
          (attached.length > 0
            ? `Attached to ${attached.length === 1 ? attached[0] : `${attached.length} instances`}`
            : undefined),
        onSelect: () => {
          setDeleteTarget(volume);
          setDeleteDisplay(volume);
          setDeleteError(null);
        },
      },
    ];
  };

  if (isLoading) return <LoadingLottiePage />;

  // A failed read is not an empty list. Rendered before the table so the filtered-empty row
  // cannot blame a filter for a request that did not return.
  if (isError && !data) {
    return (
      <PageReadError
        title="ISO Images"
        description="Custom ISO storage volumes that can be attached to VMs as boot media"
        noun="ISO images"
        error={error}
        onRetry={() => void refetch()}
      />
    );
  }

  return (
    <div className="p-8 space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-3xl font-bold">ISO Images</h1>
          <p className="text-muted-foreground mt-2">
            Custom ISO storage volumes that can be attached to VMs as boot media
          </p>
        </div>
        <div className="flex items-center gap-2">
          <RefreshButton
            label="Refresh ISO images"
            lastUpdatedAt={listReadAt("/storage/volumes", dataUpdatedAt)}
            onRefresh={refreshNow}
          />
          {/* Partner+ only; the upload endpoint requires Partner. */}
          {canUpload && (
            <Button
              onClick={() => setUploadOpen(true)}
              disabled={isReadOnly}
              title={isReadOnly ? "Action disabled in read-only mode" : "Upload an ISO"}
            >
              <UploadCloud className="h-4 w-4 mr-2" />
              Upload ISO
            </Button>
          )}
        </div>
      </div>

      <UnreachableNodesBanner
        noun="ISO images"
        nodes={reach.unreachable}
        partialNodes={reach.partial}
        lateNodes={reach.late}
        reasons={reach.reasons}
      />

      <Card>
        <CardHeader className="space-y-4">
          <CardTitle>ISO Images</CardTitle>
          <TableToolbar filters={filters} noun="ISO images" />
        </CardHeader>
        <CardContent>
          {focus.hidden && (
            <RowFocusNotice label={focus.hidden.label} onShow={focus.showHidden} className="mb-4" />
          )}
          <Table>
            <TableHeader>
              <TableRow>
                <SortableTableHead label="Name" field="name" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                <SortableTableHead label="Pool" field="pool" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                {nodes.length > 0 && (
                  <SortableTableHead label="Cluster" field="node" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                )}
                <SortableTableHead label="Used By" field="used_by" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                <SortableTableHead label="Project" field="project" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                <SortableTableHead label="Used By Projects" field="projects" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                {/* Not sortable and not a value, so it carries its name for a screen reader
                    rather than a visible label that would read as another column of data. */}
                {canManage && (
                  <TableHead pinned="end" className="w-12 text-right">
                    <span className="sr-only">Actions</span>
                  </TableHead>
                )}
              </TableRow>
            </TableHeader>
            <TableBody>
              {paginated.length === 0 ? (
                // A filtered-empty list gets its own row: "yet" with a scene would read as a first run.
                filters.activeFilterCount > 0 ? (
                  <TableEmptyRow colSpan={columnCount} icon={Disc} illustration={NoMatchIllustration} title="No ISO images match the filters" />
                ) : (
                  <TableEmptyRow
                    colSpan={columnCount}
                    icon={Disc}
                    illustration={IsoImagesIllustration}
                    title="No ISO images yet"
                    description={canUpload ? 'Use "Upload ISO" to add one.' : undefined}
                  />
                )
              ) : (
                paginated.map((v: any) => (
                  <TableRow key={isoRowKey(v)} {...focus.rowProps(isoRowKey(v))}>
                    <TableCell className="font-medium">{v.name}</TableCell>
                    <TableCell>
                      {v.pool}
                    </TableCell>
                    {nodes.length > 0 && (
                      <TableCell><NodeLink clusterId={v.node} /></TableCell>
                    )}
                    <TableCell>
                      <UsedByCell
                        usedBy={v.used_by}
                        noun="instances"
                        subjectName={v.name}
                        emptyLabel="Not used"
                        onOpen={() => usedBy.openUsage(isoSubject(v))}
                      />
                    </TableCell>
                    <TableCell>{v.project || EMPTY_VALUE}</TableCell>
                    <TableCell>
                      <ProjectsCell
                        usedBy={v.used_by}
                        subjectName={v.name}
                        onOpen={() => usedBy.openProjects(isoSubject(v))}
                      />
                    </TableCell>
                    {canManage && (
                      <TableCell pinned="end" className="text-right">
                        <RowActions
                          triggerLabel={`Actions for ISO ${v.name}`}
                          actions={actionsFor(v)}
                        />
                      </TableCell>
                    )}
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
          <DataTablePagination
            currentPage={currentPage}
            totalPages={totalPages}
            pageSize={pageSize}
            totalItems={sorted.length}
            onPageChange={setCurrentPage}
            onPageSizeChange={(size) => {
              setPageSize(size);
              setCurrentPage(1);
            }}
          />
        </CardContent>
      </Card>

      <UsedByDialog {...usedBy.dialogProps} />

      {/* The dialog is gated as well as its trigger: its picker reads /nodes/names, which
          refuses a Tenant. */}
      {canUpload && (
        <IsoUploadDialog
          open={uploadOpen}
          onOpenChange={closeUpload}
          onUploaded={(volume) => {
            uploaded.current = volume;
            void refetch();
          }}
        />
      )}

      <DestructiveConfirmDialog
        open={!!deleteTarget}
        onOpenChange={(next) => {
          if (!next) closeDelete();
        }}
        title={`Delete ISO ${deleteDisplay?.name ?? ""}?`}
        description={
          <>
            This removes the volume from pool {deleteDisplay?.pool} on {deleteDisplay?.node}.
            Upload the ISO again to get it back; nothing else on the cluster keeps a copy.
          </>
        }
        confirmLabel="Delete ISO"
        pendingLabel="Deleting"
        pending={deleteVolume.isPending}
        error={deleteError}
        onConfirm={confirmDelete}
      />
    </div>
  );
}

// Suspense is required because useTableFilters reads useSearchParams, which opts the
// component out of prerendering.
export default function IsoImagesPage() {
  return (
    <Suspense fallback={<LoadingLottiePage />}>
      <IsoImagesContent />
    </Suspense>
  );
}

// Built on click for the chosen row, never during the table's render pass. An ISO volume has
// no devices, rules or capacity, so its only extra panel is its config; with an empty config
// the dialog renders no tab strip.
function isoSubject(volume: StorageVolumeInfo): UsedBySubject {
  const config = volume.config ?? {};
  return {
    kind: "volumes",
    name: volume.name,
    node: volume.node,
    description: volume.description || undefined,
    usedBy: volume.used_by ?? [],
    facts: [
      { label: "Pool", value: volume.pool },
      { label: "Cluster", value: <NodeLink clusterId={volume.node} /> },
      { label: "Project", value: volume.project || "default" },
      // The member that holds a local volume. Host detail, so a Tenant's row has none.
      ...(volume.location ? [{ label: "Cluster Member", value: volume.location }] : []),
      { label: "Content Type", value: volume.content_type },
    ],
    panels: Object.keys(config).length
      ? [{ id: "config", label: "Configuration", kind: "config", entries: config }]
      : [],
  };
}
