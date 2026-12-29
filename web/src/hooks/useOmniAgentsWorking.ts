// Which agents and tasks have a turn running, for the spinners on their rows. The server
// answers for the agent's task workers and older chats; the sidebar's session lists carry
// the caller's own loaded chats live, so a chat that starts spins before the next poll.

import { useCallback, useMemo, useSyncExternalStore } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { getSessionState } from "@/hooks/useSessionState";
import { liveSessionsInCache, subscribeToSessionLists } from "@/lib/liveSessions";
import { OMNI_AGENTS_WORKING_QUERY_KEY, getOmniAgentsWorking } from "@/lib/omniAgentsApi";

/** How often the server's answer refreshes; a hidden tab doesn't poll. */
export const OMNI_AGENTS_WORKING_REFETCH_MS = 3_000;

export interface OmniAgentsWorkingView {
  /** Whether the agent with this id has a turn running. */
  agentWorking: (agentId: string) => boolean;
}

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
  const subscribe = useCallback(
    (onChange: () => void) => subscribeToSessionLists(queryClient, onChange),
    [queryClient],
  );
  const snapshot = useCallback(() => runningProjectsInCache(queryClient), [queryClient]);
  const cached = useSyncExternalStore(subscribe, snapshot, snapshot);
  return useMemo(() => {
    const agents = new Set(data?.agents ?? []);
    for (const projectId of cached ? cached.split("\n") : []) agents.add(projectId);
    return { agentWorking: (agentId) => agents.has(agentId) };
  }, [data, cached]);
}

/** Whether a worker on a task has a turn running, by its board and ticket ids. */
export function useWorkingTasks(): (projectId: string, ticketId: string) => boolean {
  const { data } = useQuery(workingQuery);
  return useMemo(() => {
    const tasks = new Set(
      (data?.tasks ?? []).map((task) => taskKey(task.project_id, task.ticket_id)),
    );
    return (projectId, ticketId) => tasks.has(taskKey(projectId, ticketId));
  }, [data]);
}

const taskKey = (projectId: string, ticketId: string) => `${projectId}\u0000${ticketId}`;
