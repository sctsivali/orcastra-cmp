"use client";

import * as React from "react";
import { Check, Eye, KeyRound, RotateCw, Trash2, X } from "lucide-react";
import { Badge, type BadgeTone } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DataTablePagination } from "@/components/ui/data-table-pagination";
import { EmptyState } from "@/components/ui/empty-state";
import { NodeLink } from "@/components/ui/node-link";
import { ReadErrorState } from "@/components/ui/read-error-state";
import { Skeleton } from "@/components/ui/skeleton";
import { SortableTableHead } from "@/components/ui/sortable-table-head";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { TableEmptyRow, TableSubText } from "@/components/ui/table-text";
import { TableToolbar } from "@/components/ui/table-toolbar";
import { DisconnectedIllustration, NoMatchIllustration } from "@/components/illustrations/scenes/states";
import { UsersIllustration } from "@/components/illustrations/scenes/onboarding";
import { useClusterAccessToAnswer, useRetryAccess } from "@/hooks/use-cluster-access";
import { useReadOnlyMode } from "@/hooks/use-read-only-mode";
import { useTableFilters } from "@/hooks/use-table-filters";
import { useTableSort } from "@/hooks/use-table-sort";
import { toast } from "@/hooks/use-toast";
import type {
  AccessHolder, AccessRequestToAnswer, ClusterAccessToAnswer, ClusterViewer,
} from "@/lib/cluster-access";
import { TABLE_PAGE_SIZE, TABLE_PAGE_SIZES } from "@/lib/pagination";
import { defineTable, fromSort } from "@/lib/table-filter";
import { formatDate, formatRelativeTime, plural } from "@/lib/utils";
import {
  ApproveAccessDialog, DeclineAccessDialog, RemoveViewerDialog, type ApproveTarget,
} from "./answer-dialogs";
import { requestStatus } from "./request-status";

/** A request still being settled, or someone who may look: both are "who, which cluster, where it stands". */
interface AccessRow {
  key: string;
  email: string;
  cluster: string;
  holders: AccessHolder[];
  status: string;
  tone: BadgeTone | "muted";
  note?: string;
  /** What needs a person first. */
  rank: number;
  request?: AccessRequestToAnswer;
  viewer?: ClusterViewer;
}

const holderNames = (holders: AccessHolder[]): string[] =>
  holders.map((holder) => holder.name ?? "Registered without an organization");

function rowsOf(data: ClusterAccessToAnswer | undefined): AccessRow[] {
  if (!data) return [];
  return [
    ...data.requests.map((request): AccessRow => {
      const { label, tone, note } = requestStatus(request);
      return {
        key: request.id,
        email: request.requester_email,
        cluster: request.cluster_id,
        holders: request.organizations,
        status: label,
        tone,
        note,
        rank: request.state === "pending" ? 0 : request.state === "failed" ? 1 : 2,
        request,
      };
    }),
    ...data.viewers.map((viewer): AccessRow => ({
      key: `viewer-${viewer.id}`,
      email: viewer.user_email,
      cluster: viewer.cluster_id,
      holders: [viewer.organization],
      status: "View Only",
      tone: "muted",
      note: `Given by ${viewer.granted_by} on ${formatDate(viewer.created_at)}.`,
      rank: 3,
      viewer,
    })),
  ];
}

// An id, because the other User Groups sections render their own filtered tables under this tab.
const ACCESS = defineTable<AccessRow>()({
  id: "cluster-access",
  searchPlaceholder: "Search person or cluster",
  defaultSort: { field: "status", direction: "asc" },
  searchExtra: (row) => holderNames(row.holders),
  columns: [
    { field: "person", label: "Person", sort: (r) => r.email, search: (r) => r.email, filter: fromSort("text") },
    {
      field: "cluster",
      label: "Cluster",
      sort: (r) => r.cluster,
      search: (r) => r.cluster,
      facet: (r) => r.cluster,
      facetSpec: { role: "node", primary: true },
    },
    { field: "status", label: "Status", sort: (r) => r.rank, facet: (r) => r.status, facetSpec: { primary: true } },
  ],
});

const COLUMN_COUNT = 4;

function RowButton({
  icon: Icon, label, subject, ...props
}: React.ComponentProps<typeof Button> & { icon: typeof Check; label: string; subject: string }) {
  return (
    <Button type="button" variant="outline" size="sm" className="h-8 gap-1.5" {...props}>
      <Icon className="h-3.5 w-3.5" aria-hidden="true" />
      {label}<span className="sr-only"> {subject}</span>
    </Button>
  );
}

type Open =
  | { kind: "approve"; target: ApproveTarget }
  | { kind: "decline"; request: AccessRequestToAnswer }
  | { kind: "remove"; viewer: ClusterViewer };

/**
 * Settings > User Groups > Access Requests: who asked for a cluster, and who may look at one.
 * Carries the Suspense boundary the filter hook needs: it reads the query string.
 */
export function AccessRequestsPanel() {
  return (
    <React.Suspense fallback={<Skeleton className="h-64 rounded-xl" />}>
      <AccessRequestsList />
    </React.Suspense>
  );
}

function AccessRequestsList() {
  const { data, isLoading, error, refetch } = useClusterAccessToAnswer();
  const { isReadOnly } = useReadOnlyMode();
  const retry = useRetryAccess();
  const [open, setOpen] = React.useState<Open | null>(null);
  const close = () => setOpen(null);
  const titleRef = React.useRef<HTMLHeadingElement>(null);
  const blocked = isReadOnly ? "Disabled in read-only mode" : undefined;

  // Memoised: a fresh array every render would re-run the filter pass over unchanged rows.
  const rows = React.useMemo(() => rowsOf(data), [data]);
  const [page, setPage] = React.useState(1);
  const [pageSize, setPageSize] = React.useState(TABLE_PAGE_SIZE);
  const resetPage = React.useCallback(() => setPage(1), []);
  // A section of a settings tab, so its filters stay out of the address bar.
  const filters = useTableFilters(ACCESS, rows, { onFilterChange: resetPage, syncUrl: false });
  const { sortField, sortDirection, handleSort, sortItems } = useTableSort(
    ACCESS.sortAccessors, ACCESS.defaultSort.field, ACCESS.defaultSort.direction, resetPage,
  );
  const sorted = React.useMemo(() => sortItems(filters.filteredRows), [sortItems, filters.filteredRows]);
  const totalPages = Math.max(1, Math.ceil(sorted.length / pageSize));
  // Clamped on read: a request that settles shrinks the list under the reader.
  const currentPage = Math.min(page, totalPages);
  const paged = sorted.slice((currentPage - 1) * pageSize, currentPage * pageSize);

  // important: claimed synchronously. isPending reaches the button only on the next render.
  const retrying = React.useRef(false);
  const sendAgain = async (request: AccessRequestToAnswer) => {
    if (retrying.current) return;
    retrying.current = true;
    try {
      await retry.mutateAsync(request.id);
      toast({ title: "Approval sent again", description: request.requester_email });
    } catch (cause) {
      toast({
        title: "Could not send the approval again",
        description: cause instanceof Error ? cause.message : "Try again.",
        variant: "destructive",
      });
    } finally {
      retrying.current = false;
      // The button leaves with the state it was for, and focus would fall back to the page.
      requestAnimationFrame(() => {
        if (document.activeElement === document.body) titleRef.current?.focus({ preventScroll: true });
      });
    }
  };

  const requestActions = (request: AccessRequestToAnswer) => {
    const subject = `for ${request.requester_email} on ${request.cluster_id}`;
    const pending = request.state === "pending";
    const settling = request.state === "waiting" && !request.can_retry;
    return (
      <>
        {pending && (
          <RowButton
            icon={Check} label="Approve" subject={subject} disabled={isReadOnly} title={blocked}
            onClick={() => setOpen({
              kind: "approve",
              target: {
                requestId: request.id,
                clusterId: request.cluster_id,
                email: request.requester_email,
                organizations: request.organizations,
                matchCode: request.match_code,
                raising: false,
              },
            })}
          />
        )}
        {request.can_retry && (
          <RowButton
            icon={RotateCw} label="Retry" subject={subject} title={blocked}
            disabled={isReadOnly || retry.isPending}
            onClick={() => void sendAgain(request)}
          />
        )}
        {!settling && (
          <RowButton
            icon={X} label={pending ? "Decline" : "Close"} subject={subject} disabled={isReadOnly} title={blocked}
            onClick={() => setOpen({ kind: "decline", request })}
          />
        )}
      </>
    );
  };

  const viewerActions = (viewer: ClusterViewer) => {
    const subject = `for ${viewer.user_email} on ${viewer.cluster_id}`;
    const requestId = viewer.request_id;
    return (
      <>
        {requestId && !viewer.organization.full_access_blocked && (
          <RowButton
            icon={KeyRound} label="Give Full Access" subject={subject} disabled={isReadOnly} title={blocked}
            onClick={() => setOpen({
              kind: "approve",
              target: {
                requestId,
                clusterId: viewer.cluster_id,
                email: viewer.user_email,
                organizations: [viewer.organization],
                raising: true,
              },
            })}
          />
        )}
        <RowButton
          icon={Trash2} label="Remove" subject={subject} disabled={isReadOnly} title={blocked}
          onClick={() => setOpen({ kind: "remove", viewer })}
        />
      </>
    );
  };

  const head = (label: string, field: "person" | "cluster" | "status", className?: string) => (
    <SortableTableHead
      label={label} field={field} currentField={sortField} direction={sortDirection} onSort={handleSort}
      className={className}
    />
  );
  const actionsOf = (row: AccessRow) =>
    row.request ? requestActions(row.request) : row.viewer ? viewerActions(row.viewer) : null;
  // On a phone the cluster and the buttons move into the cells beside them: the reason and what to
  // do about it would otherwise sit past the edge of a sideways scroll.
  const clusterOf = (row: AccessRow) => (
    <>
      <NodeLink clusterId={row.cluster} wrap />
      <TableSubText wrap>{holderNames(row.holders).join(", ")}</TableSubText>
    </>
  );

  return (
    <Card>
      <CardHeader>
        <CardTitle ref={titleRef} tabIndex={-1} className="focus:outline-none">Access Requests</CardTitle>
        <CardDescription className="mt-1.5">
          People who asked for a cluster you run, and who may view one without changing it.
        </CardDescription>
      </CardHeader>
      <CardContent>
        {isLoading ? (
          <div className="space-y-2" role="status">
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-12 w-full" />
            <span className="sr-only">Loading access requests…</span>
          </div>
        ) : error && !data ? (
          <ReadErrorState
            illustration={DisconnectedIllustration} noun="access requests" error={error}
            onRetry={() => void refetch()}
          />
        ) : rows.length === 0 ? (
          <EmptyState
            icon={KeyRound}
            illustration={UsersIllustration}
            title="No access requests"
            description="When someone tries to register a cluster you already run, they can ask you for access. The request shows here."
          />
        ) : (
          <>
            <TableToolbar filters={filters} noun="entries" pageSize={pageSize} className="mb-4" />
            <div className="rounded-md border">
              <Table>
                <TableHeader>
                  <TableRow>
                    {head("Person", "person")}
                    {head("Cluster", "cluster", "hidden sm:table-cell")}
                    {head("Status", "status")}
                    <TableHead className="hidden sm:table-cell"><span className="sr-only">Actions</span></TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {paged.length === 0 ? (
                    <TableEmptyRow
                      colSpan={COLUMN_COUNT}
                      icon={KeyRound}
                      illustration={NoMatchIllustration}
                      title="No entries match the current filters"
                      description={`${plural(filters.activeFilterCount, "filter")} active on ${plural(rows.length, "row")}.`}
                      action={<Button variant="outline" size="sm" onClick={() => filters.clearAll()}>Clear filters</Button>}
                    />
                  ) : paged.map((row) => (
                    <TableRow key={row.key} data-testid={row.viewer ? "cluster-viewer-row" : "access-request-row"}>
                      <TableCell className="font-medium">
                        <span className="break-all">{row.email}</span>
                        {row.request && (
                          <TableSubText>Asked {formatRelativeTime(Date.parse(row.request.created_at))}</TableSubText>
                        )}
                        <div className="mt-2 font-normal sm:hidden">{clusterOf(row)}</div>
                      </TableCell>
                      <TableCell className="hidden sm:table-cell">{clusterOf(row)}</TableCell>
                      <TableCell className="min-w-44">
                        <Badge variant={row.tone}>
                          {row.viewer && <Eye className="mr-1 h-3 w-3" aria-hidden="true" />}
                          {row.status}
                        </Badge>
                        {row.note && <TableSubText wrap className="mt-1 max-w-xs">{row.note}</TableSubText>}
                        <div className="mt-2 flex flex-wrap gap-1.5 sm:hidden">{actionsOf(row)}</div>
                      </TableCell>
                      <TableCell className="hidden sm:table-cell">
                        <div className="flex flex-wrap justify-end gap-1.5">{actionsOf(row)}</div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
            {totalPages > 1 && (
              <div className="mt-4">
                <DataTablePagination
                  currentPage={currentPage}
                  totalPages={totalPages}
                  pageSize={pageSize}
                  pageSizeOptions={[...TABLE_PAGE_SIZES]}
                  totalItems={sorted.length}
                  onPageChange={setPage}
                  onPageSizeChange={(size) => { setPageSize(size); setPage(1); }}
                />
              </div>
            )}
          </>
        )}
      </CardContent>
      {open?.kind === "approve" && <ApproveAccessDialog target={open.target} onClose={close} fallbackFocus={titleRef} />}
      {open?.kind === "decline" && <DeclineAccessDialog request={open.request} onClose={close} fallbackFocus={titleRef} />}
      {open?.kind === "remove" && <RemoveViewerDialog viewer={open.viewer} onClose={close} fallbackFocus={titleRef} />}
    </Card>
  );
}
