// Which agents have a turn running or a task in hand, for the spinners on their rows. The
// server answers for each agent's own board and older chats; the sidebar's session lists carry
// the caller's own loaded chats live, so a chat that starts spins before the next poll.

import { useCallback, useMemo, useSyncExternalStore } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { useTaskFiledUpdates } from "@/hooks/useTaskFiledUpdates";
import { getSessionState } from "@/hooks/useSessionState";
import { liveSessionsInCache, subscribeToSessionLists } from "@/lib/liveSessions";
import { OMNI_AGENTS_WORKING_QUERY_KEY, getOmniAgentsWorking } from "@/lib/omniAgentsApi";

/** How often the server's answer refreshes, its board cache's lifetime; a hidden tab doesn't poll. */
export const OMNI_AGENTS_WORKING_REFETCH_MS = 10_000;

/** Longest a tap waits for the first answer, which a busy server can take many seconds to give. */
export const OMNI_AGENTS_WORKING_TAP_WAIT_MS = 5_000;

export interface OmniAgentsWorkingView {
  /** Whether the agent with this id has a turn running. */
  agentWorking: (agentId: string) => boolean;
  /** Numbers of the agent's own tasks that wait on the viewer, oldest first. */
  agentNeedsYou: (agentId: string) => readonly number[];
  /**
   * The same numbers for a tap. Before the first answer arrives, it waits a few seconds for
   * one, so a tap on a freshly loaded page still opens the task that waits on the viewer.
   */
  agentNeedsYouForTap: (agentId: string) => Promise<readonly number[]>;
  /** How many questions wait on the viewer across these agents, each counted once. */
  questionsWaiting: (agentIds: readonly string[]) => number;
}

const NONE: readonly number[] = [];

/** The projects of the cached sessions with a turn running, as a stable sorted string. */
function runningProjectsInCache(queryClient: ReturnType<typeof useQueryClient>): string {
  const projects = new Set<string>();
  for (const row of liveSessionsInCache(queryClient).values()) {
    const state = getSessionState(row);
    if (row.project_id && state?.kind === "running" && !state.background) {
      projects.add(row.project_id);
    }
  }
  return [...projects].sort().join("\n");
}

const workingQuery = {
  queryKey: OMNI_AGENTS_WORKING_QUERY_KEY,
  queryFn: ({ signal }: { signal: AbortSignal }) => getOmniAgentsWorking(signal),
  refetchInterval: OMNI_AGENTS_WORKING_REFETCH_MS,
  // A spinner isn't worth a retry storm; the next poll tries again.
  // custom-lint: disable-next=web-transient-retry -- the refetch interval is the retry
  retry: false,
};

export function useOmniAgentsWorking({ enabled = true } = {}): OmniAgentsWorkingView {
  const queryClient = useQueryClient();
  const { data } = useQuery({ ...workingQuery, enabled });
  // A task filed or moved on an agent's board can start its spinner before the next poll.
  useTaskFiledUpdates(() => {
    void queryClient.invalidateQueries(
      { queryKey: OMNI_AGENTS_WORKING_QUERY_KEY, exact: true },
      { cancelRefetch: false },
    );
  });
  const subscribe = useCallback(
    (onChange: () => void) => subscribeToSessionLists(queryClient, onChange),
    [queryClient],
  );
  const snapshot = useCallback(() => runningProjectsInCache(queryClient), [queryClient]);
  const cached = useSyncExternalStore(subscribe, snapshot, snapshot);
  return useMemo(() => {
    const agents = new Set(data?.agents ?? []);
    for (const projectId of cached ? cached.split("\n") : []) agents.add(projectId);
    const needsYou = data?.needs_you ?? {};
    const asks = data?.needs_you_asks ?? {};
    return {
      agentWorking: (agentId) => agents.has(agentId),
      agentNeedsYou: (agentId) => needsYou[agentId] ?? NONE,
      agentNeedsYouForTap: async (agentId) => {
        // The cache, not this render's data: the first answer may have landed since.
        const known = queryClient.getQueryData<typeof data>(OMNI_AGENTS_WORKING_QUERY_KEY);
        if (known) return known.needs_you?.[agentId] ?? NONE;
        let timer: number | undefined;
        try {
          const answer = await Promise.race([
            queryClient.fetchQuery(workingQuery),
            new Promise<undefined>((resolve) => {
              timer = window.setTimeout(resolve, OMNI_AGENTS_WORKING_TAP_WAIT_MS);
            }),
          ]);
          return answer?.needs_you?.[agentId] ?? NONE;
        } catch {
          return NONE;
        } finally {
          window.clearTimeout(timer);
        }
      },
      questionsWaiting: (agentIds) => {
        const keys = new Set<string>();
        let unkeyed = 0;
        for (const id of agentIds) {
          if (asks[id]) for (const key of asks[id]) keys.add(key);
          else unkeyed += (needsYou[id] ?? NONE).length;
        }
        return keys.size + unkeyed;
      },
    };
  }, [data, cached, queryClient]);
}
