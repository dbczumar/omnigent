// Live "Needs you" feed and atomic bulk-unblock mutation for systemic failures.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTaskFiledUpdates } from "@/hooks/useTaskFiledUpdates";
import { GOALS_QUERY_KEY } from "@/lib/goalsApi";
import {
  bulkUnblockSystemicBlocker,
  getNeedsYouFeed,
  NEEDS_YOU_QUERY_KEY,
  type SystemicBlockerGroup,
} from "@/lib/needsYouApi";

export const NEEDS_YOU_REFETCH_MS = 2_000;
const GLOBAL_TASKS_QUERY_KEY = ["global-tasks"] as const;

export function useNeedsYouFeed(enabled = true) {
  const queryClient = useQueryClient();
  useTaskFiledUpdates(() => {
    if (!enabled) return;
    void queryClient.invalidateQueries({ queryKey: NEEDS_YOU_QUERY_KEY });
    void queryClient.invalidateQueries({ queryKey: GOALS_QUERY_KEY });
  });
  return useQuery({
    queryKey: NEEDS_YOU_QUERY_KEY,
    queryFn: ({ signal }) => getNeedsYouFeed(signal),
    enabled,
    refetchOnMount: "always",
    refetchInterval: NEEDS_YOU_REFETCH_MS,
    refetchIntervalInBackground: false,
  });
}

export function useBulkUnblock() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (blocker: SystemicBlockerGroup) =>
      bulkUnblockSystemicBlocker(blocker.group_key ?? blocker.id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: NEEDS_YOU_QUERY_KEY });
      void queryClient.invalidateQueries({ queryKey: GLOBAL_TASKS_QUERY_KEY });
      void queryClient.invalidateQueries({ queryKey: GOALS_QUERY_KEY });
    },
  });
}
