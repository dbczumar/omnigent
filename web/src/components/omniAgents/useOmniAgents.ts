// The Omni Agents list query and the sidebar's view of which projects and
// sessions belong to an agent, shared so every reader caches the list the same way.

import { queryOptions, useQuery } from "@tanstack/react-query";
import { useCallback, useMemo } from "react";

import {
  agentOfChat,
  DELETED_OMNI_AGENTS_QUERY_KEY,
  listDeletedOmniAgents,
  listOmniAgents,
  OMNI_AGENTS_QUERY_KEY,
  type OmniAgent,
} from "@/lib/omniAgentsApi";

/** How long a read of the agents list stays fresh; writes invalidate it sooner. */
export const OMNI_AGENTS_STALE_TIME_MS = 15_000;

/** The Agents sidebar's poll, so specialists an agent creates appear without a reload. */
export const OMNI_AGENTS_LIVE_REFETCH_MS = 3_000;

const EMPTY_AGENTS: OmniAgent[] = [];

/**
 * Query options for the Omni Agents list. `live` adds the sidebar's poll; only the
 * always-mounted Agents section sets it, and every other reader shares its cache.
 */
export function omniAgentsQueryOptions({
  enabled = true,
  live = false,
}: { enabled?: boolean; live?: boolean } = {}) {
  return queryOptions({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    enabled,
    staleTime: OMNI_AGENTS_STALE_TIME_MS,
    ...(live ? { refetchInterval: OMNI_AGENTS_LIVE_REFETCH_MS } : {}),
  });
}

/** The Omni Agent with `agentId`, or `null` while loading, when absent, or when `agentId` is null. */
export function useOmniAgent(agentId: string | null): OmniAgent | null {
  const { data = EMPTY_AGENTS } = useQuery(omniAgentsQueryOptions({ enabled: agentId !== null }));
  return useMemo(
    () => (agentId ? (data.find((agent) => agent.id === agentId) ?? null) : null),
    [agentId, data],
  );
}

/** The Omni Agent a chat belongs to, or `null` for an ordinary session. */
export function useOmniAgentOfChat(
  conversation: { labels?: Record<string, string> | null; project_id?: string | null } | null,
  enabled: boolean,
): OmniAgent | null {
  const agentId =
    enabled && conversation ? agentOfChat(conversation.labels, conversation.project_id) : null;
  return useOmniAgent(agentId);
}

export interface OmniAgentSidebarFilter<Project extends { id: string | null }> {
  /** The projects to list under Projects: those not backing an Omni Agent. */
  projects: Project[];
  /** True for a session listed under Agents, which Projects and Sessions leave out. */
  isOmniAgentConversation: (conversation: {
    labels?: Record<string, string> | null;
    project_id?: string | null;
  }) => boolean;
}

/**
 * Keep Omni Agents' backing projects and threads out of the sidebar's Projects and
 * Sessions, so each agent appears once under Agents. Deleted agents count too: their
 * projects stay hidden rather than resurfacing as folders.
 */
export function useOmniAgentSidebarFilter<Project extends { id: string | null }>(
  rawProjects: Project[],
  enabled: boolean,
): OmniAgentSidebarFilter<Project> {
  const { data: agents } = useQuery(omniAgentsQueryOptions({ enabled }));
  const { data: deletedAgents } = useQuery({
    queryKey: DELETED_OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listDeletedOmniAgents(signal),
    enabled,
    staleTime: OMNI_AGENTS_STALE_TIME_MS,
  });
  const agentProjectIds = useMemo(() => {
    const ids = new Set<string>();
    for (const agent of [...(agents ?? []), ...(deletedAgents ?? [])]) {
      ids.add(agent.id);
      if (agent.project_id) ids.add(agent.project_id);
    }
    return ids;
  }, [agents, deletedAgents]);
  const projects = useMemo(
    () =>
      agentProjectIds.size === 0
        ? rawProjects
        : rawProjects.filter((project) => project.id === null || !agentProjectIds.has(project.id)),
    [rawProjects, agentProjectIds],
  );
  const isOmniAgentConversation = useCallback(
    (conversation: { labels?: Record<string, string> | null; project_id?: string | null }) =>
      Boolean(conversation.project_id && agentProjectIds.has(conversation.project_id)) ||
      agentOfChat(conversation.labels, conversation.project_id) !== null,
    [agentProjectIds],
  );
  return { projects, isOmniAgentConversation };
}
