import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import {
  listAgentNotices,
  listAgentWatches,
  listAllActiveWatches,
  type LiveWatchUpdateInput,
  resolveAgentNotice,
  resolveAgentWatch,
  updateAgentWatch,
} from "@/lib/proactiveApi";

export const PROACTIVE_WATCHES_QUERY_KEY = ["proactive", "watches"] as const;
export const PROACTIVE_NOTICES_QUERY_KEY = ["proactive", "notices"] as const;

export function useAgentWatches(agentId: string | null) {
  return useQuery({
    queryKey: [...PROACTIVE_WATCHES_QUERY_KEY, "agent", agentId],
    queryFn: ({ signal }) => listAgentWatches(agentId!, signal),
    enabled: Boolean(agentId),
    staleTime: 15_000,
  });
}

export function useAllActiveWatches(enabled = true) {
  return useQuery({
    queryKey: [...PROACTIVE_WATCHES_QUERY_KEY, "all"],
    queryFn: ({ signal }) => listAllActiveWatches(signal),
    enabled,
    staleTime: 15_000,
  });
}

export function useAgentNotices(agentId: string | null) {
  return useQuery({
    queryKey: [...PROACTIVE_NOTICES_QUERY_KEY, "agent", agentId],
    queryFn: ({ signal }) => listAgentNotices(agentId!, signal),
    enabled: Boolean(agentId),
    staleTime: 15_000,
  });
}

export function useUpdateWatch() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      agentId,
      watchId,
      input,
    }: {
      agentId: string;
      watchId: string;
      input: LiveWatchUpdateInput;
    }) => updateAgentWatch(agentId, watchId, input),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: PROACTIVE_WATCHES_QUERY_KEY });
    },
  });
}

export function useResolveWatch() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      agentId,
      watchId,
      summary,
    }: {
      agentId: string;
      watchId: string;
      summary?: string;
    }) => resolveAgentWatch(agentId, watchId, summary),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: PROACTIVE_WATCHES_QUERY_KEY });
    },
  });
}

export function useResolveNotice() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ agentId, noticeId }: { agentId: string; noticeId: string }) =>
      resolveAgentNotice(agentId, noticeId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: PROACTIVE_NOTICES_QUERY_KEY });
    },
  });
}
