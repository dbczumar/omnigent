import { useQuery } from "@tanstack/react-query";

import { globalTaskKeys, listGlobalTasks } from "@/lib/globalTasksApi";

/**
 * How many tasks wait on the viewer, as the Tasks page's "Needs you" group counts them.
 *
 * Reads the page's default list under the same key, so the nav and the page share one
 * request and an answered ask (which invalidates every Tasks list) updates both.
 * Every ask the viewer answers is in "mine", so the default list holds them all.
 */
export function useNeedsYouCount(enabled: boolean): number {
  const query = useQuery({
    queryKey: globalTaskKeys.list("mine", 7),
    queryFn: ({ signal }) => listGlobalTasks("mine", 7, signal),
    refetchInterval: 30_000,
    enabled,
  });
  if (!enabled) return 0;
  return query.data?.data.filter((task) => task.needs_you).length ?? 0;
}
