"use client";

import { useState } from "react";
import { History } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DataTablePagination } from "@/components/ui/data-table-pagination";
import { EmptyState } from "@/components/ui/empty-state";
import { NodeLink } from "@/components/ui/node-link";
import { ReadErrorState } from "@/components/ui/read-error-state";
import { Skeleton } from "@/components/ui/skeleton";
import { SortableTableHead } from "@/components/ui/sortable-table-head";
import { Table, TableBody, TableCell, TableHeader, TableRow } from "@/components/ui/table";
import { TableEmptyRow, TableEmptyValue } from "@/components/ui/table-text";
import { TableToolbar } from "@/components/ui/table-toolbar";
import { ACTIVITY_DAYS, useMyActivity } from "@/hooks/use-account-activity";
import { defineTable, fromSort } from "@/lib/table-filter";
import { formatDateTimeSeconds, formatLabel, toMillis } from "@/lib/utils";
import { APIError } from "@/types/api";
import type { ClusterLogEntry } from "@/types/tasks";
import { useAccountTable } from "./use-account-table";
import { ActivityIllustration, TasksIllustration } from "@/components/illustrations/scenes/activity";
import { AccessGateIllustration, DisconnectedIllustration, NoMatchIllustration } from "@/components/illustrations/scenes/states";

const READ = 100;
// The cluster log answers at most this many lines per read.
const MAX_LINES = 500;

/** What the result column says. Plain text: a table cell carries no chip. */
function outcome(entry: ClusterLogEntry): string {
  if (entry.result === "denied") return "Refused";
  if (entry.result === "failure") return "Failed";
  return entry.result ? formatLabel(entry.result) : "Done";
}

const ACTIVITY = defineTable<ClusterLogEntry>()({
  id: "my-activity",
  searchPlaceholder: "Search your activity",
  defaultSort: { field: "time", direction: "desc" },
  columns: [
    { field: "time", label: "Time", sort: (e) => toMillis(e.ts), filter: fromSort("date", { horizon: "past" }) },
    { field: "action", label: "Action", sort: (e) => e.message, search: (e) => e.message, filter: fromSort("text") },
    {
      field: "node",
      label: "Cluster",
      sort: (e) => e.cluster_id,
      facet: (e) => e.cluster_id,
      facetSpec: { role: "node", primary: true, emptyLabel: "No cluster" },
    },
    {
      field: "project",
      label: "Project",
      sort: (e) => e.project,
      facet: (e) => e.project,
      facetSpec: { role: "project", emptyLabel: "No project" },
    },
    { field: "result", label: "Result", sort: (e) => outcome(e), facet: (e) => outcome(e), facetSpec: { primary: true } },
  ],
});

/**
 * Settings > Account: what this account did in the dashboard, from its own lines in the cluster
 * log. The server scopes the read: an account reads only its own lines here.
 */
export function MyActivity() {
  const [limit, setLimit] = useState(READ);
  const query = useMyActivity(limit);
  const entries = query.data?.entries ?? [];
  // The log is served only while the task journal is on (TASK_JOURNAL_ENABLED).
  const turnedOff = query.error instanceof APIError && query.error.status === 404;
  const { filters, sort, paged, pagination } = useAccountTable(ACTIVITY, entries);
  type Field = (typeof ACTIVITY.columns)[number]["field"];
  const head = (field: Field, label: string) => (
    <SortableTableHead label={label} field={field} currentField={sort.sortField} direction={sort.sortDirection} onSort={sort.handleSort} />
  );

  return (
    <Card>
      <CardHeader className="illo-card">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1.5">
            <CardTitle>My Activity</CardTitle>
            <CardDescription>
              What you did in this dashboard in the last {ACTIVITY_DAYS} days: sign-ins, changes to
              instances, keys and settings, and anything refused. Work the dashboard does by itself is
              not listed.
            </CardDescription>
          </div>
          <ActivityIllustration size="sm" className="-mt-1" />
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {query.isPending ? (
          <div role="status" aria-label="Loading your activity">
            <Skeleton className="h-40 w-full" />
          </div>
        ) : turnedOff ? (
          <EmptyState
            icon={History}
            illustration={AccessGateIllustration}
            title="The activity log is turned off on this server"
            description="Your administrator can turn it on."
          />
        ) : query.isError ? (
          <ReadErrorState illustration={DisconnectedIllustration} noun="activity" error={query.error} onRetry={() => void query.refetch()} />
        ) : entries.length === 0 ? (
          <EmptyState
            icon={History}
            illustration={TasksIllustration}
            title={`Nothing in the last ${ACTIVITY_DAYS} days`}
            description="Changes you make and your sign-ins are listed here."
          />
        ) : (
          <>
            <TableToolbar filters={filters} noun="entries" pageSize={pagination.pageSize} />
            <div className="rounded-md border">
              <Table>
                <TableHeader>
                  <TableRow>
                    {head("time", "Time")}
                    {head("action", "Action")}
                    {head("node", "Cluster")}
                    {head("project", "Project")}
                    {head("result", "Result")}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {paged.length === 0 ? (
                    <TableEmptyRow
                      colSpan={ACTIVITY.columns.length}
                      icon={History}
                      illustration={NoMatchIllustration}
                      title="Nothing matches the current filters"
                      action={
                        <Button variant="outline" size="sm" onClick={() => filters.clearAll()}>
                          Clear filters
                        </Button>
                      }
                    />
                  ) : (
                    paged.map((entry) => (
                      <TableRow key={entry.id} data-action={entry.action}>
                        <TableCell className="whitespace-nowrap">{formatDateTimeSeconds(entry.ts)}</TableCell>
                        <TableCell className="break-words">{entry.message}</TableCell>
                        <TableCell className="break-words"><NodeLink clusterId={entry.cluster_id} /></TableCell>
                        <TableCell className="break-words">
                          {entry.project ?? <TableEmptyValue label="No project" />}
                        </TableCell>
                        <TableCell className="whitespace-nowrap">{outcome(entry)}</TableCell>
                      </TableRow>
                    ))
                  )}
                </TableBody>
              </Table>
              <DataTablePagination {...pagination} />
            </div>
            {query.data?.has_more && limit < MAX_LINES && (
              <div className="flex justify-end">
                <Button variant="outline" size="sm" disabled={query.isFetching} onClick={() => setLimit(MAX_LINES)}>
                  Read up to {MAX_LINES}
                </Button>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
