"use client";

import { Fragment, Suspense, useCallback, useMemo, useState } from "react";
import { Building2, ChevronDown, ChevronRight, Plus, Server, ShieldCheck, Trash2, UserCog, UserPlus } from "lucide-react";
import { DisconnectedIllustration, NoMatchIllustration } from "@/components/illustrations/scenes/states";
import { OrganizationsIllustration } from "@/components/illustrations/scenes/onboarding";
import { OrganizationClustersDialog } from "@/components/integrations/organization-clusters-dialog";
import { TenantAccessDialog } from "@/components/tenant-access-dialog";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DataTablePagination } from "@/components/ui/data-table-pagination";
import { EmptyState } from "@/components/ui/empty-state";
import { ReadErrorState } from "@/components/ui/read-error-state";
import { RowActions, type RowAction } from "@/components/ui/row-actions";
import { Skeleton } from "@/components/ui/skeleton";
import { SortableTableHead } from "@/components/ui/sortable-table-head";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { TableEmptyRow, TableSubText } from "@/components/ui/table-text";
import { TableToolbar } from "@/components/ui/table-toolbar";
import { usePermissions } from "@/hooks/use-permissions";
import { useReadOnlyMode } from "@/hooks/use-read-only-mode";
import { useTableFilters } from "@/hooks/use-table-filters";
import { useTableSort } from "@/hooks/use-table-sort";
import { TABLE_PAGE_SIZE, TABLE_PAGE_SIZES } from "@/lib/pagination";
import { defineTable, fromSort } from "@/lib/table-filter";
import type { OperatorOrganization, OrganizationPerson } from "../api";
import {
  AddMemberDialog, ChangeMemberDialog, CreateOrganizationDialog, type MemberChange,
} from "./organization-dialogs";
import { useOperatorOrganizations } from "./use-operators";

const COLUMN_COUNT = 5;

const ORGANIZATIONS = defineTable<OperatorOrganization>()({
  id: "organizations",
  searchPlaceholder: "Search organizations or members",
  defaultSort: { field: "name", direction: "asc" },
  searchExtra: (org) => org.members.flatMap((person) => [person.user_email, person.display_name ?? ""]),
  columns: [
    {
      field: "name", label: "Organization", sort: (org) => org.name.toLowerCase(),
      search: (org) => `${org.name} ${org.slug}`, filter: fromSort("text"),
    },
    { field: "members", label: "Members", sort: (org) => org.members.length, filter: fromSort("number", { unit: "count" }) },
    { field: "clusters", label: "Clusters", sort: (org) => org.clusters.length, filter: fromSort("number", { unit: "count" }) },
  ],
});

/** Where an operator's status changes what being in the organization means. */
function standing(person: OrganizationPerson): string | null {
  if (person.operator_hidden) return null;
  if (!person.operator_status) return "No operator signs in with this address";
  if (person.operator_status === "revoked") return "Revoked, cannot sign in";
  if (person.operator_status === "deleted") return "Deleted, cannot sign in";
  return null;
}

function OrganizationsTable() {
  const { isAdmin } = usePermissions();
  const { isReadOnly } = useReadOnlyMode();
  const query = useOperatorOrganizations();
  const [expanded, setExpanded] = useState<number | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [addingTo, setAddingTo] = useState<number | null>(null);
  const [clustersOf, setClustersOf] = useState<number | null>(null);
  const [change, setChange] = useState<MemberChange | null>(null);
  const [accessOf, setAccessOf] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(TABLE_PAGE_SIZE);

  const organizations = useMemo(() => query.data ?? [], [query.data]);
  const resetPage = useCallback(() => setPage(1), []);
  const filters = useTableFilters(ORGANIZATIONS, organizations, { onFilterChange: resetPage, syncUrl: false });
  const { sortField, sortDirection, handleSort, sortItems } = useTableSort(
    ORGANIZATIONS.sortAccessors, ORGANIZATIONS.defaultSort.field, ORGANIZATIONS.defaultSort.direction, resetPage,
  );
  const sorted = useMemo(() => sortItems(filters.filteredRows), [filters.filteredRows, sortItems]);
  const totalPages = Math.max(1, Math.ceil(sorted.length / pageSize));
  const currentPage = Math.min(page, totalPages);
  const rows = sorted.slice((currentPage - 1) * pageSize, currentPage * pageSize);

  // The current row, so a change made in a dialog shows in the list it was made from.
  const byId = (id: number | null) => organizations.find((org) => org.id === id);
  const adding = byId(addingTo);
  const binding = byId(clustersOf);

  const actionsFor = (org: OperatorOrganization, person: OrganizationPerson): RowAction[] => {
    const actions: RowAction[] = [];
    if (org.manageable && person.role === "tenant" && person.operator_role === "tenant") {
      actions.push({ id: "access", label: "Access", icon: ShieldCheck, onSelect: () => setAccessOf(person.user_email) });
    }
    if (isReadOnly) return actions;
    if (isAdmin && person.operator_uuid && !person.creator) {
      const role = person.role === "partner" ? "tenant" : "partner";
      actions.push({
        id: "role",
        label: role === "partner" ? "Make Partner" : "Make Tenant",
        icon: UserCog,
        onSelect: () => setChange({ kind: role, organization: org, person }),
        unavailableReason: role === "partner" && person.operator_role === "tenant"
          ? "Their own role is Tenant. Make them a Partner under Operators first."
          : undefined,
      });
    }
    if (person.removable) {
      actions.push({
        id: "remove",
        label: "Remove",
        icon: Trash2,
        destructive: true,
        separatorBefore: actions.length > 0,
        onSelect: () => setChange({ kind: "remove", organization: org, person }),
        unavailableReason: person.creator
          ? "They created this organization and run it either way. Revoke the operator to take that away."
          : undefined,
      });
    }
    return actions;
  };

  const create = (
    <Button size="sm" onClick={() => setCreateOpen(true)} disabled={isReadOnly} className="shrink-0">
      <Plus className="mr-2 h-4 w-4" aria-hidden="true" />Create Organization
    </Button>
  );

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
          <div>
            <CardTitle>Organizations</CardTitle>
            <CardDescription className="mt-1.5">
              A Partner of an organization manages its Tenants and answers requests for its clusters.
            </CardDescription>
          </div>
          {organizations.length > 0 && create}
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {query.isLoading ? (
          <Skeleton className="h-48 rounded-xl" />
        ) : query.isError && !query.data ? (
          <ReadErrorState illustration={DisconnectedIllustration} noun="organizations" error={query.error} onRetry={() => void query.refetch()} />
        ) : organizations.length === 0 ? (
          <EmptyState
            icon={Building2}
            illustration={OrganizationsIllustration}
            title="No organizations yet"
            description="Create one to share clusters with other operators and to give Tenants access."
            action={create}
          />
        ) : (
          <>
            <TableToolbar filters={filters} noun="organizations" pageSize={pageSize} />
            <Table data-testid="mini-organizations-table">
              <TableHeader>
                <TableRow>
                  <TableHead className="w-8"><span className="sr-only">Members</span></TableHead>
                  <SortableTableHead label="Organization" field="name" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                  <SortableTableHead label="Members" field="members" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                  {/* node-link: exempt a count of clusters, not the name of one */}
                  <SortableTableHead label="Clusters" field="clusters" currentField={sortField} direction={sortDirection} onSort={handleSort} />
                  <TableHead className="w-10"><span className="sr-only">Actions</span></TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.length === 0 ? (
                  <TableEmptyRow colSpan={COLUMN_COUNT} icon={Building2} illustration={NoMatchIllustration} title="No organization matches the current filters" />
                ) : rows.map((org) => {
                  const open = expanded === org.id;
                  return (
                    <Fragment key={org.id}>
                      <TableRow data-row-key={org.id}>
                        <TableCell>
                          <Button variant="ghost" size="icon" className="h-7 w-7" aria-expanded={open}
                            aria-label={open ? `Hide members of ${org.name}` : `Show members of ${org.name}`}
                            onClick={() => setExpanded(open ? null : org.id)}>
                            {open ? <ChevronDown className="h-4 w-4" aria-hidden="true" /> : <ChevronRight className="h-4 w-4" aria-hidden="true" />}
                          </Button>
                        </TableCell>
                        <TableCell className="break-words">
                          {org.name}
                          {org.description && <TableSubText wrap>{org.description}</TableSubText>}
                        </TableCell>
                        <TableCell>{org.members.length}</TableCell>
                        <TableCell>{org.clusters.length}</TableCell>
                        <TableCell>
                          {org.manageable && !isReadOnly && (
                            <RowActions
                              triggerLabel={`Actions for ${org.name}`}
                              actions={[
                                { id: "add", label: "Add Member", icon: UserPlus, onSelect: () => setAddingTo(org.id) },
                                { id: "clusters", label: "Clusters", icon: Server, onSelect: () => setClustersOf(org.id) },
                              ]}
                            />
                          )}
                        </TableCell>
                      </TableRow>
                      {open && (
                        <TableRow className="bg-muted/30 hover:bg-muted/30">
                          <TableCell />
                          <TableCell colSpan={COLUMN_COUNT - 1}>
                            {org.members.length === 0 ? (
                              <p className="text-sm text-muted-foreground">Nobody is in this organization.</p>
                            ) : (
                              <ul className="divide-y" aria-label={`Members of ${org.name}`}>
                                {org.members.map((person) => {
                                  const actions = actionsFor(org, person);
                                  const note = standing(person);
                                  return (
                                    <li key={person.user_email} className="flex items-center gap-3 py-2 text-sm">
                                      <div className="min-w-0 flex-1">
                                        <p className="break-all">{person.display_name || person.user_email}</p>
                                        {person.display_name && <TableSubText wrap className="break-all">{person.user_email}</TableSubText>}
                                        {note && <TableSubText wrap>{note}</TableSubText>}
                                      </div>
                                      <span className="shrink-0 text-muted-foreground">
                                        {person.creator ? "Creator" : person.role === "partner" ? "Partner" : "Tenant"}
                                      </span>
                                      <div className="flex w-8 shrink-0 justify-end">
                                        {actions.length > 0 && <RowActions triggerLabel={`Actions for ${person.user_email} in ${org.name}`} actions={actions} />}
                                      </div>
                                    </li>
                                  );
                                })}
                              </ul>
                            )}
                          </TableCell>
                        </TableRow>
                      )}
                    </Fragment>
                  );
                })}
              </TableBody>
            </Table>
            {totalPages > 1 && (
              <DataTablePagination
                currentPage={currentPage} totalPages={totalPages} pageSize={pageSize}
                pageSizeOptions={[...TABLE_PAGE_SIZES]} totalItems={sorted.length} onPageChange={setPage}
                onPageSizeChange={(size) => { setPageSize(size); setPage(1); }}
              />
            )}
          </>
        )}
      </CardContent>

      {createOpen && (
        <CreateOrganizationDialog onClose={() => setCreateOpen(false)} onCreated={setExpanded} />
      )}
      {adding && (
        <AddMemberDialog
          organization={adding} isAdmin={isAdmin} onClose={() => setAddingTo(null)}
          onAdded={() => setExpanded(adding.id)}
        />
      )}
      {change && <ChangeMemberDialog change={change} onClose={() => setChange(null)} />}
      {binding && (
        <OrganizationClustersDialog
          organization={{ ...binding, cluster_bindings: binding.clusters }}
          onOpenChange={(open) => { if (!open) setClustersOf(null); }}
        />
      )}
      {accessOf && (
        <TenantAccessDialog
          userEmail={accessOf}
          userOrgIds={organizations
            .filter((org) => org.manageable && org.members.some((m) => m.user_email === accessOf && m.role === "tenant"))
            .map((org) => org.id)}
          open
          onOpenChange={(open) => { if (!open) setAccessOf(null); }}
        />
      )}
    </Card>
  );
}

/** Organizations: who runs each one, who is in it, and which clusters it has. */
export function OrganizationsPanel(): JSX.Element {
  // Suspense: useTableFilters reads useSearchParams.
  return (
    <Suspense fallback={<Skeleton className="h-64 rounded-xl" />}>
      <OrganizationsTable />
    </Suspense>
  );
}
