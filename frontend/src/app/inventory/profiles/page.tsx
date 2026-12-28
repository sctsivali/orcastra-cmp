"use client";

import { listReadAt } from "@/lib/api";
import { Suspense, useRef, useState, useMemo } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { UnreachableNodesBanner, reachabilityOf } from "@/components/ui/unreachable-nodes-banner";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Button } from "@/components/ui/button";
import { RowActions } from "@/components/ui/row-actions";
import { ProfileFormDialog } from "@/components/profiles/profile-form-dialog";
import { ProfileDeleteDialog } from "@/components/profiles/profile-delete-dialog";
import { profileActions } from "@/components/profiles/profile-row-actions";
import { usePermissions } from "@/hooks/use-permissions";
import { useReadOnlyMode } from "@/hooks/use-read-only-mode";
import { useViewOnlyClusters } from "@/hooks/use-cluster-access";
import { useToast } from "@/hooks/use-toast";
import { Role } from "@/types/rbac";
import { DataTablePagination } from "@/components/ui/data-table-pagination";
import { TableToolbar } from "@/components/ui/table-toolbar";
import {
  ProjectsCell,
  UsedByCell,
  UsedByDialog,
  useUsedByDialog,
  type UsedBySubject,
} from "@/components/used-by";
import { TableLink } from "@/components/ui/table-link";
import { OverflowText } from "@/components/ui/overflow-text";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { EMPTY_VALUE, TableEmptyRow, TableEmptyValue } from "@/components/ui/table-text";
import { Layers, Plus } from "lucide-react";
import { ProfileInfo } from "@/types/api";
import { isWriteOutcomeUnknown, useDeleteProfile, useProfiles } from "@/hooks/use-lxd";
import { LoadingLottiePage } from "@/components/loading-lottie";
import { useTableSort } from "@/hooks/use-table-sort";
import { SortableTableHead } from "@/components/ui/sortable-table-head";
import { useTableFilters } from "@/hooks/use-table-filters";
import { projectsFromUsedBy } from "@/lib/used-by";
import { defineTable, fromSort } from "@/lib/table-filter";
import { PageReadError } from "@/components/ui/read-error-state";
import { useRowFocus } from "@/hooks/use-row-focus";
import { requestRowFocus } from "@/lib/row-focus";
import { RowFocusNotice } from "@/components/ui/row-focus-notice";
import { NodeLink } from "@/components/ui/node-link";
import { plural } from "@/lib/utils";
import { ProfilesIllustration } from "@/components/illustrations/scenes/onboarding";
import { NoMatchIllustration } from "@/components/illustrations/scenes/states";

/** One key for a row and for the dialog's report of what it wrote. */
const profileRowKey = (p: { node?: string | null; project?: string | null; name: string }) =>
  `${p.node ?? ""}/${p.project || "default"}/${p.name}`;

const PROFILES = defineTable<ProfileInfo>()({
  searchPlaceholder: "Search profiles",
  defaultSort: { field: "name", direction: "asc" },
  columns: [
    { field: "name", label: "Name", sort: (p) => p.name, search: (p) => p.name, filter: fromSort("text") },
    {
      field: "description",
      label: "Description",
      sort: (p) => p.description,
      search: (p) => p.description, filter: fromSort("text") },
    {
      field: "node",
      label: "Cluster",
      sort: (p) => p.node,
      facet: (p) => p.node,
      facetSpec: { role: "node", primary: true },
    },
    { field: "devices", label: "Devices", sort: (p) => Object.keys(p.devices || {}).length, filter: fromSort("number", { unit: "count" }) },
    { field: "used_by", label: "Used By", sort: (p) => p.used_by?.length ?? 0, filter: fromSort("number", { unit: "count", presets: [{ label: "None", min: null, max: 0 }, { label: "Any", min: 1, max: null }] }) },
    {
      field: "project",
      label: "Project",
      // The project that HOLDS this record, which is a different question from the
      // `projects` column below it: that one answers who consumes it.
      sort: (p) => p.project ?? "",
      facet: (p) => p.project ?? "",
      facetSpec: { role: "project", primary: true },
    },
    {
      // filter-coverage: this is not the project dimension. It answers which projects
      // CONSUME the record, derived from used_by; the "project" column above answers which
      // one holds it and carries the project role.
      field: "projects",
      label: "Used By Projects",
      // Sorts by the project count the cell displays rather than the used_by instance count.
      sort: (p) => projectsFromUsedBy(p.used_by).length,
      facet: (p) => projectsFromUsedBy(p.used_by),
      facetSpec: { primary: true, emptyLabel: "(no project)" },
    },
    {
      field: "usage",
      label: "Usage",
      facet: (p) => (p.used_by?.length ? "In use" : "Unused"),
      facetSpec: {},
    },
  ],
});

function ProfilesContent() {
  const { data, isLoading, refreshNow, dataUpdatedAt, isError, error, refetch } = useProfiles();
  const profiles: ProfileInfo[] = useMemo(() => (data as any)?.profiles || [], [data]);
  const { toast } = useToast();
  const { hasRole } = usePermissions();
  const { isReadOnly } = useReadOnlyMode();
  const { viewOnlyReason } = useViewOnlyClusters();
  // Partner and above may write; a Tenant sees no affordance and the backend refuses anyway.
  const canManage = hasRole(Role.PARTNER);
  const deleteProfile = useDeleteProfile();

  // Nodes the fan-out could not reach, and nodes that answered but lost some rows.
  const reach = reachabilityOf(data);

  const [currentPage, setCurrentPage] = useState(1);
  const [pageSize, setPageSize] = useState(25);
  const resetPage = () => setCurrentPage(1);

  const [dialogOpen, setDialogOpen] = useState(false);
  const [editing, setEditing] = useState<ProfileInfo | undefined>(undefined);
  const [deleteTarget, setDeleteTarget] = useState<ProfileInfo | null>(null);
  // Held one render longer than deleteTarget so the dialog body does not blank while it fades.
  const [deleteDisplay, setDeleteDisplay] = useState<ProfileInfo | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  // The confirm is a click handler, so `deleting` alone cannot stop two clicks in one tick.
  const deleteInFlightRef = useRef(false);

  const openCreate = () => {
    setEditing(undefined);
    setDialogOpen(true);
  };
  const openEdit = (profile: ProfileInfo) => {
    setEditing(profile);
    setDialogOpen(true);
  };
  const openDelete = (profile: ProfileInfo) => {
    setDeleteError(null);
    setDeleteDisplay(profile);
    setDeleteTarget(profile);
  };
  const confirmDelete = async () => {
    if (!deleteTarget || deleteInFlightRef.current) return;
    deleteInFlightRef.current = true;
    setDeleting(true);
    setDeleteError(null);
    try {
      await deleteProfile.mutateAsync({
        name: deleteTarget.name,
        host: deleteTarget.node,
        project: deleteTarget.project,
      });
      toast({ title: "Profile deleted", description: `"${deleteTarget.name}" on ${deleteTarget.node}.` });
      setDeleteTarget(null);
      refreshNow();
    } catch (e) {
      if (isWriteOutcomeUnknown(e)) {
        // Not a refusal: the cluster may still finish it, and the list re-reads until it can no
        // longer be running. A retry now would only race the first delete.
        toast({
          title: "Still deleting profile",
          description: `"${deleteTarget.name}" is taking longer than usual on ${deleteTarget.node}. It leaves the list when the delete finishes.`,
        });
        setDeleteTarget(null);
        return;
      }
      // The dialog stays open with the reason (a 409 names the instances still using it).
      setDeleteError(e instanceof Error ? e.message : "Failed to delete the profile");
    } finally {
      deleteInFlightRef.current = false;
      setDeleting(false);
    }
  };


  // Derived from the rows, like the other used_by pages. A pinned role is exempt from the
  // two-value threshold, so without this gate the Cluster control would render on a scope with
  // no node and offer nothing but the empty bucket.
  const nodes = useMemo(
    () => Array.from(new Set(profiles.map((p: any) => p.node).filter(Boolean))).sort(),
    [profiles],
  );

  // Header, cell and the empty row's width move together; a mismatch renders a short row.
  const columnCount = (nodes.length > 0 ? 7 : 6) + (canManage ? 1 : 0);

  const availableFields = useMemo(
    () =>
      nodes.length > 0
        ? PROFILES.facetFields
        : PROFILES.facetFields.filter((f) => f !== "node"),
    [nodes.length],
  );

  // One dialog for the page, opened from the devices, used-by and projects cells alike.
  const usedBy = useUsedByDialog();

  const filters = useTableFilters(PROFILES, profiles, {
    onFilterChange: resetPage,
    availableFields,
  });

  const { sortField, sortDirection, handleSort, sortItems } = useTableSort(
    PROFILES.sortAccessors,
    PROFILES.defaultSort.field,
    PROFILES.defaultSort.direction,
    resetPage,
  );

  const sortedProfiles = useMemo(
    () => sortItems(filters.filteredRows),
    [filters.filteredRows, sortItems],
  );
  const focus = useRowFocus({
    list: "profiles",
    rows: profiles,
    orderedRows: sortedProfiles,
    keyOf: profileRowKey,
    pageSize,
    setPage: setCurrentPage,
    dataUpdatedAt,
    clearFilters: filters.clearAll,
  });

  const totalPages = Math.ceil(sortedProfiles.length / pageSize);
  const paginatedProfiles = sortedProfiles.slice(
    (currentPage - 1) * pageSize,
    currentPage * pageSize,
  );

  if (isLoading) {
    return <LoadingLottiePage />;
  }

  // A failed read is not an empty list. Rendered before the table so the filtered-empty row
  // cannot blame a filter for a request that did not return.
  if (isError && !data) {
    return (
      <PageReadError
        title="Profiles"
        description="Manage hypervisor configuration profiles"
        noun="profiles"
        error={error}
        onRetry={() => void refetch()}
      />
    );
  }

  return (
    <div className="p-8 space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-3xl font-bold">
            Profiles
          </h1>
          <p className="text-muted-foreground mt-2">
            Manage hypervisor configuration profiles
          </p>
        </div>
        <div className="flex items-center gap-2">
          <RefreshButton
            label="Refresh profiles"
            lastUpdatedAt={listReadAt("/profiles", dataUpdatedAt)}
            onRefresh={refreshNow}
          />
          {canManage && (
            <Button
              onClick={openCreate}
              disabled={isReadOnly}
              title={isReadOnly ? "Action disabled in read-only mode" : undefined}
            >
              <Plus className="h-4 w-4 mr-2" />
              Create Profile
            </Button>
          )}
        </div>
      </div>

      <UnreachableNodesBanner
        noun="profiles"
        nodes={reach.unreachable}
        partialNodes={reach.partial}
        lateNodes={reach.late}
        reasons={reach.reasons}
      />

      <Card>
        <CardHeader className="space-y-4">
          <CardTitle>All Profiles</CardTitle>
          <TableToolbar filters={filters} noun="profiles" />
        </CardHeader>
        <CardContent>
          {focus.hidden && (
            <RowFocusNotice label={focus.hidden.label} onShow={focus.showHidden} className="mb-4" />
          )}
          <Table>
            <TableHeader>
              <TableRow>
                <SortableTableHead label="Name" field="name" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                <SortableTableHead label="Description" field="description" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                {nodes.length > 0 && (
                  <SortableTableHead label="Cluster" field="node" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                )}
                <SortableTableHead label="Devices" field="devices" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                <SortableTableHead label="Used By" field="used_by" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                <SortableTableHead label="Project" field="project" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                <SortableTableHead label="Used By Projects" field="projects" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                {canManage && (
                  <TableHead pinned="end" className="w-12 text-right">
                    <span className="sr-only">Actions</span>
                  </TableHead>
                )}
              </TableRow>
            </TableHeader>
            <TableBody>
              {paginatedProfiles.length === 0 ? (
                <TableEmptyRow
                  colSpan={columnCount}
                  icon={Layers}
                  illustration={filters.activeFilterCount > 0 ? NoMatchIllustration : ProfilesIllustration}
                  title={filters.activeFilterCount > 0 ? "No profiles found" : "No profiles yet"}
                  description={
                    filters.activeFilterCount > 0
                      ? "No profile matches the current filters."
                      : undefined
                  }
                />
              ) : (
                // The key includes the project: every LXD project carries its own `default`
                // profile, so across projects node+name collides and React would reuse the
                // wrong row, appending rows on sort instead of reordering them.
                paginatedProfiles.map((profile: any) => (
                  <TableRow key={profileRowKey(profile)} {...focus.rowProps(profileRowKey(profile))}>
                    <TableCell className="font-medium">{profile.name}</TableCell>
                    <TableCell className="max-w-xs">
                      {profile.description ? (
                        <OverflowText
                          value={profile.description}
                          label={`description for ${profile.name}`}
                          lines={2}
                        />
                      ) : (
                        <TableEmptyValue label="No description" />
                      )}
                    </TableCell>
                    {nodes.length > 0 && (
                      <TableCell><NodeLink clusterId={profile.node} /></TableCell>
                    )}
                    <TableCell>
                      {Object.keys(profile.devices || {}).length > 0 ? (
                        <TableLink
                          onClick={() => usedBy.openPanel(profileSubject(profile), "devices")}
                          aria-label={`Show the devices in ${profile.name}`}
                        >
                          {plural(Object.keys(profile.devices).length, "device")}
                        </TableLink>
                      ) : (
                        <TableEmptyValue label="No devices" />
                      )}
                    </TableCell>
                    <TableCell>
                      <UsedByCell
                        usedBy={profile.used_by}
                        noun="instances"
                        subjectName={profile.name}
                        emptyLabel="Not used"
                        onOpen={() => usedBy.openUsage(profileSubject(profile))}
                      />
                    </TableCell>
                    <TableCell>{profile.project || EMPTY_VALUE}</TableCell>
                    <TableCell>
                      <ProjectsCell
                        usedBy={profile.used_by}
                        subjectName={profile.name}
                        onOpen={() => usedBy.openProjects(profileSubject(profile))}
                      />
                    </TableCell>
                    {canManage && (
                      <TableCell pinned="end" className="text-right">
                        <RowActions
                          actions={profileActions({
                            profile,
                            isReadOnly,
                            viewOnlyReason: viewOnlyReason(profile.node),
                            onEdit: () => openEdit(profile),
                            onDelete: () => openDelete(profile),
                          })}
                          triggerLabel={`Actions for profile ${profile.name}`}
                        />
                      </TableCell>
                    )}
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>

          {totalPages > 1 && (
            <div className="mt-4">
              <DataTablePagination
                currentPage={currentPage}
                totalPages={totalPages}
                pageSize={pageSize}
                totalItems={sortedProfiles.length}
                onPageChange={setCurrentPage}
                onPageSizeChange={(size) => {
                  setPageSize(size);
                  setCurrentPage(1);
                }}
              />
            </div>
          )}
        </CardContent>
      </Card>

      <UsedByDialog {...usedBy.dialogProps} />
      {canManage && (
        <>
          <ProfileFormDialog
            open={dialogOpen}
            onOpenChange={setDialogOpen}
            existing={editing}
            onSaved={(saved) => {
              if (saved.created) requestRowFocus("profiles", profileRowKey(saved), saved.name);
              // The write already succeeded; a failed refresh shows as the list's own error state.
              void Promise.resolve(refreshNow()).catch(() => undefined);
            }}
          />
          <ProfileDeleteDialog
            open={deleteTarget !== null}
            onOpenChange={(next) => {
              if (!next && !deleting) setDeleteTarget(null);
            }}
            profile={deleteTarget ?? deleteDisplay}
            pending={deleting}
            error={deleteError}
            onConfirm={confirmDelete}
          />
        </>
      )}
    </div>
  );
}

// Suspense is required because useTableFilters reads useSearchParams, which opts the
// component out of prerendering.
export default function ProfilesPage() {
  return (
    <Suspense fallback={<LoadingLottiePage />}>
      <ProfilesContent />
    </Suspense>
  );
}

// Built on click, for the one row the operator chose. The Configuration panel is where
// profile.config shows: limits.cpu, limits.memory, security.* and cloud-init.*.
function profileSubject(profile: ProfileInfo): UsedBySubject {
  const devices = profile.devices ?? {};
  const config = profile.config ?? {};
  return {
    kind: "profiles",
    name: profile.name,
    node: profile.node,
    description: profile.description || undefined,
    usedBy: profile.used_by ?? [],
    facts: [
      { label: "Cluster", value: <NodeLink clusterId={profile.node} /> },
      { label: "Project", value: profile.project || "default" },
      { label: "Devices", value: Object.keys(devices).length },
      { label: "Config Keys", value: Object.keys(config).length },
    ],
    panels: [
      { id: "devices", label: "Devices", kind: "devices", devices },
      { id: "config", label: "Configuration", kind: "config", entries: config },
    ],
  };
}
