import { useQuery, useQueryClient } from "@tanstack/react-query";

import { type ChildSessionInfo, childSessionsQueryKey } from "@/hooks/useChildSessions";
import { useOptionalLoadedConversations } from "@/hooks/useSidebarData";
import {
  listOmniAgents,
  OMNI_AGENT_THREAD_LABEL,
  OMNI_AGENTS_QUERY_KEY,
} from "@/lib/omniAgentsApi";
import { getSessionSlim } from "@/lib/sessionsApi";
import { childPrimaryLabel } from "@/shell/subagentLabel";

/** A session's display title and kind, or ``null`` while unknown or unreadable. */
export interface SessionLabel {
  title: string;
  isSubagent: boolean;
}

/**
 * Title of session ``sessionId`` for a pill. Reads the sidebar's loaded rows,
 * then the subagents of ``currentSessionId``, then the shared
 * ``["session", id]`` cache, and fetches that session only when all three miss.
 *
 * :param sessionId: Session to label, or ``null`` to skip.
 * :param currentSessionId: Session being viewed, whose subagents are checked.
 * :returns: The label, or ``null`` while loading or when the session is unreadable.
 */
export function useSessionLabel(
  sessionId: string | null,
  currentSessionId: string | null,
): SessionLabel | null {
  const queryClient = useQueryClient();
  const loaded = useOptionalLoadedConversations();
  const row = sessionId
    ? loaded?.pages.flatMap((page) => page.data).find((candidate) => candidate.id === sessionId)
    : undefined;
  const child =
    sessionId && currentSessionId && !row
      ? queryClient
          .getQueryData<ChildSessionInfo[]>(childSessionsQueryKey(currentSessionId))
          ?.find((candidate) => candidate.id === sessionId)
      : undefined;
  const cached = row !== undefined || child !== undefined;
  const snapshot = useQuery({
    queryKey: ["session", sessionId] as const,
    queryFn: () => getSessionSlim(sessionId as string),
    enabled: sessionId !== null && !cached,
    staleTime: Infinity,
    // An unreadable sender stays "another session" for the tab, not one lookup per bubble.
    retry: false,
    retryOnMount: false,
  });
  const session = snapshot.data;
  // An agent's thread goes by the agent's name, as its own header shows it, not the chat title.
  const agentId = (row?.labels ?? session?.labels)?.[OMNI_AGENT_THREAD_LABEL] || null;
  const projectId = row ? (row.project_id ?? null) : (session?.projectId ?? null);
  const agents = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
    // The Agents nav loads the same list, so this is usually a cache read.
    enabled: agentId !== null || projectId !== null,
  });
  // The thread's own label decides first; a subagent inside an agent's project keeps its title.
  const topLevel = row ? !row.parent_session_id : !session?.parentSessionId;
  const agentName =
    (agentId !== null ? agents.data?.find((agent) => agent.id === agentId) : undefined)?.name ||
    (projectId !== null && topLevel
      ? agents.data?.find((agent) => agent.project_id === projectId)?.name
      : undefined) ||
    null;
  if (row)
    return {
      title: agentName ?? (row.title || "Untitled session"),
      isSubagent: !!row.parent_session_id,
    };
  if (child) return { title: childPrimaryLabel(child), isSubagent: true };
  if (!session) return null;
  return {
    title: agentName ?? (session.title || "Untitled session"),
    isSubagent: !!session.parentSessionId,
  };
}
