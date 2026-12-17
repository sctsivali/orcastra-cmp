"use client";

import { useCallback, useMemo, useState } from "react";
import { useTableFilters } from "@/hooks/use-table-filters";
import { useTableSort } from "@/hooks/use-table-sort";
import type { CompiledTable } from "@/lib/table-filter";
import { TABLE_PAGE_SIZE, TABLE_PAGE_SIZES } from "@/lib/pagination";

/**
 * Filter, then sort, then page one of the Account tab's tables, as the house tables do. Filters
 * stay out of the address bar: two tables share this tab and their state is per visit.
 */
export function useAccountTable<T, F extends string>(table: CompiledTable<T, F>, rows: readonly T[]) {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(TABLE_PAGE_SIZE);
  const resetPage = useCallback(() => setPage(1), []);
  const filters = useTableFilters(table, rows, { onFilterChange: resetPage, syncUrl: false });
  const sort = useTableSort(table.sortAccessors, table.defaultSort.field, table.defaultSort.direction, resetPage);
  const { sortItems } = sort;
  const sorted = useMemo(() => sortItems(filters.filteredRows), [sortItems, filters.filteredRows]);
  // Clamped on read: an effect would snap the reader back a page and paint one wrong frame first.
  const totalPages = Math.max(1, Math.ceil(sorted.length / pageSize));
  const currentPage = Math.min(page, totalPages);
  return {
    filters,
    sort,
    paged: sorted.slice((currentPage - 1) * pageSize, currentPage * pageSize),
    pagination: {
      currentPage,
      totalPages,
      totalItems: sorted.length,
      pageSize,
      pageSizeOptions: [...TABLE_PAGE_SIZES],
      onPageChange: setPage,
      onPageSizeChange: (size: number) => {
        setPageSize(size);
        setPage(1);
      },
    },
  };
}
