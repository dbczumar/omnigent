import { QueryClient, QueryClientContext, skipToken, useQuery } from "@tanstack/react-query";
import { useContext, useMemo } from "react";
import {
  agentOfChat,
  OMNI_AGENT_TASK_CHAT_LABEL,
  OMNI_AGENTS_QUERY_KEY,
  type OmniAgent,
} from "@/lib/omniAgentsApi";
import type { Session } from "@/lib/types";

// Read by isolated renders with no QueryClientProvider; it never fetches.
const NO_QUERY_CLIENT = new QueryClient();

/** The agent the chat talks with (its thread, or a chat about one of its tasks), from the cached session snapshot (no fetch); else null. */
export function useOmniAgentThreadId(conversationId: string | null): string | null {
  const queryClient = useContext(QueryClientContext) ?? NO_QUERY_CLIENT;
  // The `useSession` cache key; `skipToken` reads what's there without fetching.
  const { data } = useQuery<Session>(
    { queryKey: ["session", conversationId], queryFn: skipToken },
    queryClient,
  );
  return agentOfChat(data?.labels, data?.projectId);
}

/**
 * The task the chat is about when it's the viewer's chat about one of an agent's tasks, from
 * the cached session snapshot (no fetch); else null.
 */
export function useTaskChatTask(
  conversationId: string | null,
): { projectId: string; ticketId: string } | null {
  const queryClient = useContext(QueryClientContext) ?? NO_QUERY_CLIENT;
  const { data } = useQuery<Session>(
    { queryKey: ["session", conversationId], queryFn: skipToken },
    queryClient,
  );
  const ticketId = data?.labels?.[OMNI_AGENT_TASK_CHAT_LABEL];
  const projectId = data?.projectId;
  return useMemo(
    () => (ticketId && projectId ? { projectId, ticketId } : null),
    [projectId, ticketId],
  );
}

/** Whether the chat is an Omni Agent thread, from the cached session snapshot (no fetch). */
export function useIsOmniAgentThread(conversationId: string | null): boolean {
  return useOmniAgentThreadId(conversationId) !== null;
}

/**
 * The thread's agent from the agents list the nav already loads (no fetch): null when the
 * chat isn't an agent's thread, or the list hasn't loaded or doesn't hold it.
 */
export function useOmniAgentThreadAgent(conversationId: string | null): OmniAgent | null {
  const queryClient = useContext(QueryClientContext) ?? NO_QUERY_CLIENT;
  const agentId = useOmniAgentThreadId(conversationId);
  const { data } = useQuery<OmniAgent[]>(
    { queryKey: OMNI_AGENTS_QUERY_KEY, queryFn: skipToken },
    queryClient,
  );
  if (!agentId) return null;
  return data?.find((agent) => agent.id === agentId) ?? null;
}

/** The name of the agent whose thread the chat is, from the cached agent list; else null. */
export function useOmniAgentName(conversationId: string | null): string | null {
  return useOmniAgentThreadAgent(conversationId)?.name || null;
}
