"use client";

import { useState } from "react";
import { useSession } from "next-auth/react";
import { LogIn } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { DataTablePagination } from "@/components/ui/data-table-pagination";
import { EmptyState } from "@/components/ui/empty-state";
import { OverflowText } from "@/components/ui/overflow-text";
import { ReadErrorState } from "@/components/ui/read-error-state";
import { Skeleton } from "@/components/ui/skeleton";
import { SortableTableHead } from "@/components/ui/sortable-table-head";
import { Table, TableBody, TableCell, TableHeader, TableRow } from "@/components/ui/table";
import { TableEmptyRow, TableEmptyValue, TableSubText } from "@/components/ui/table-text";
import { TableToolbar } from "@/components/ui/table-toolbar";
import { useAccountSignIns } from "@/hooks/use-account-activity";
import { previousSignIn, type AccountSignIn } from "@/lib/account-api";
import { defineTable, fromSort } from "@/lib/table-filter";
import { describeUserAgent } from "@/lib/user-agent";
import { formatDateTime, toMillis } from "@/lib/utils";
import { useAccountTable } from "./use-account-table";
import { ActivityIllustration } from "@/components/illustrations/scenes/activity";
import { DisconnectedIllustration, NoMatchIllustration } from "@/components/illustrations/scenes/states";
import { SignInIllustration } from "@/components/illustrations/scenes/account";

const FIRST_READ = 20;
// The most the server lists (services/account_sign_ins.MAX_HISTORY).
const ALL = 100;

function browserName(entry: AccountSignIn): string | null {
  if (!entry.user_agent) return null;
  return describeUserAgent(entry.user_agent) ?? "Unrecognised client";
}

const SIGN_INS = defineTable<AccountSignIn>()({
  id: "sign-ins",
  searchPlaceholder: "Search sign-ins by browser or address",
  defaultSort: { field: "time", direction: "desc" },
  columns: [
    { field: "time", label: "Time", sort: (e) => toMillis(e.signed_in_at), filter: fromSort("date", { horizon: "past" }) },
    {
      field: "browser",
      label: "Browser",
      sort: (e) => browserName(e),
      facet: (e) => browserName(e),
      facetSpec: { primary: true, emptyLabel: "Not recorded" },
      search: (e) => e.user_agent,
    },
    {
      field: "address",
      label: "Address",
      sort: (e) => e.client_ip,
      search: (e) => e.client_ip,
      filter: fromSort("text"),
    },
  ],
});

/** One line for the summary: when, and from what, in words. */
function summary(entry: AccountSignIn | null, none: string): string {
  if (!entry) return none;
  const where = [describeUserAgent(entry.user_agent), entry.client_ip].filter(Boolean).join(", ");
  return where ? `${formatDateTime(entry.signed_in_at)} · ${where}` : formatDateTime(entry.signed_in_at);
}

function SignInRow({ entry, isCurrent }: { entry: AccountSignIn; isCurrent: boolean }) {
  const notes = [isCurrent ? "This session" : null, entry.method === "certificate" ? "With a certificate" : null]
    .filter(Boolean)
    .join(" · ");
  return (
    <TableRow data-current={isCurrent || undefined}>
      <TableCell className="whitespace-nowrap">
        {formatDateTime(entry.signed_in_at)}
        {notes && <TableSubText>{notes}</TableSubText>}
      </TableCell>
      <TableCell className="max-w-[22rem]">
        {entry.user_agent ? (
          <div className="min-w-0">
            <span>{browserName(entry)}</span>
            {/* The browser's own words, for anyone comparing versions exactly. */}
            <div className="text-xs text-muted-foreground">
              <OverflowText
                value={entry.user_agent}
                label={`browser details for the sign-in at ${formatDateTime(entry.signed_in_at)}`}
              />
            </div>
          </div>
        ) : (
          <TableEmptyValue label="Browser not recorded" />
        )}
      </TableCell>
      <TableCell className="whitespace-nowrap font-mono">
        {entry.client_ip ?? <TableEmptyValue label="Address not recorded" />}
      </TableCell>
    </TableRow>
  );
}

/** Settings > Account: the account's own sign-ins, this session marked, the one before it named. */
export function SignInActivity() {
  const { data: session } = useSession();
  const [limit, setLimit] = useState(FIRST_READ);
  const query = useAccountSignIns(limit);
  const items = query.data?.items ?? [];
  const currentId = session?.signInId;
  const current = currentId ? items.find((item) => item.id === currentId) ?? null : null;
  const previous = previousSignIn(items, currentId);
  const retentionDays = query.data?.retention_days ?? 365;
  const { filters, sort, paged, pagination } = useAccountTable(SIGN_INS, items);

  return (
    <Card>
      <CardHeader className="illo-card">
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0 space-y-1.5">
            <CardTitle>Sign-In Activity</CardTitle>
            <CardDescription>
              Every sign-in to this dashboard from the last {retentionDays} days. If you see one you do not
              recognise, change your password at your identity provider and tell your administrator.
            </CardDescription>
          </div>
          <SignInIllustration size="sm" className="-mt-1" />
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        {query.isPending ? (
          <div className="space-y-2" role="status" aria-label="Loading sign-in activity">
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-32 w-full" />
          </div>
        ) : query.isError ? (
          <ReadErrorState illustration={DisconnectedIllustration} noun="sign-ins" error={query.error} onRetry={() => void query.refetch()} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={LogIn}
            illustration={ActivityIllustration}
            title="No sign-in recorded yet"
            description="Sign-ins are recorded from this version of Orcastra on. Your next sign-in will be listed here."
          />
        ) : (
          <>
            <dl className="grid gap-3 sm:grid-cols-2">
              <div className="rounded-md border p-3">
                <dt className="text-xs font-medium text-muted-foreground">This Session</dt>
                <dd className="mt-1 break-words text-sm">{summary(current, "Not recorded for this session")}</dd>
              </div>
              <div className="rounded-md border p-3">
                <dt className="text-xs font-medium text-muted-foreground">Previous Sign-In</dt>
                <dd className="mt-1 break-words text-sm">{summary(previous, "None before this session")}</dd>
              </div>
            </dl>

            <TableToolbar filters={filters} noun="sign-ins" pageSize={pagination.pageSize} />
            <div className="rounded-md border">
              <Table>
                <TableHeader>
                  <TableRow>
                    <SortableTableHead label="Time" field="time" currentField={sort.sortField} direction={sort.sortDirection} onSort={sort.handleSort} />
                    <SortableTableHead label="Browser" field="browser" currentField={sort.sortField} direction={sort.sortDirection} onSort={sort.handleSort} />
                    <SortableTableHead label="Address" field="address" currentField={sort.sortField} direction={sort.sortDirection} onSort={sort.handleSort} />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {paged.length === 0 ? (
                    <TableEmptyRow
                      colSpan={SIGN_INS.columns.length}
                      icon={LogIn}
                      illustration={NoMatchIllustration}
                      title="No sign-in matches the current filters"
                      action={
                        <Button variant="outline" size="sm" onClick={() => filters.clearAll()}>
                          Clear filters
                        </Button>
                      }
                    />
                  ) : (
                    paged.map((entry) => <SignInRow key={entry.id} entry={entry} isCurrent={entry.id === currentId} />)
                  )}
                </TableBody>
              </Table>
              <DataTablePagination {...pagination} />
            </div>

            <div className="flex flex-col gap-2 text-xs text-muted-foreground sm:flex-row sm:items-start sm:justify-between">
              <div className="space-y-1">
                {items.some((item) => !item.client_ip) && (
                  <p>An address is recorded only when the dashboard runs behind a proxy it trusts to name it.</p>
                )}
                <p>Failed sign-in attempts are recorded by your identity provider, not here.</p>
              </div>
              {limit < ALL && items.length >= limit && (
                <Button variant="outline" size="sm" className="shrink-0" disabled={query.isFetching} onClick={() => setLimit(ALL)}>
                  Show up to {ALL}
                </Button>
              )}
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}
