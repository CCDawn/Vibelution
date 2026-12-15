import { useCallback, useMemo } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  READ_CURSORS_QUERY_KEY,
  fetchReadCursors,
  markReadCursors,
  type MarkReadEntry,
  type ReadCursorEntry,
  type ReadCursorsPayload,
} from "../../api/readCursors";
import { buildReadCursorIndex } from "./teamUnreadModel";

/**
 * Server-backed read cursors for the rail unread projection.
 *
 * Reads are cached for a minute; a mark-read mutation writes the returned
 * snapshot into the same cache so the badge drops immediately without
 * refetching the whole conversation index.
 */
export function useReadCursors() {
  const queryClient = useQueryClient();
  const query = useQuery<ReadCursorsPayload>({
    queryKey: READ_CURSORS_QUERY_KEY,
    queryFn: ({ signal }) => fetchReadCursors(signal),
    staleTime: 60_000,
  });
  const { mutate, isPending } = useMutation<ReadCursorsPayload, Error, readonly MarkReadEntry[]>({
    mutationFn: async (entries) => {
      // Each response replaces the full index. Keep batches in submission order.
      let snapshot = await markReadCursors(entries.slice(0, 400));
      for (let offset = 400; offset < entries.length; offset += 400) {
        snapshot = await markReadCursors(entries.slice(offset, offset + 400));
      }
      return snapshot;
    },
    onSuccess: (payload) => {
      queryClient.setQueryData(READ_CURSORS_QUERY_KEY, payload);
    },
  });
  const markRead = useCallback(
    (entries: readonly MarkReadEntry[]) => {
      if (!entries.length) return;
      mutate(entries);
    },
    [mutate],
  );
  const cursors: readonly ReadCursorEntry[] = query.data?.cursors ?? [];
  const index = useMemo(() => buildReadCursorIndex(cursors), [cursors]);
  return {
    index,
    cursors,
    loaded: query.isSuccess,
    markRead,
    updatedAt: query.dataUpdatedAt,
    pending: isPending,
  };
}
