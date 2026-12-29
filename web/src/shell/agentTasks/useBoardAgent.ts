import { useQuery } from "@tanstack/react-query";

import { listOmniAgents, OMNI_AGENTS_QUERY_KEY, type OmniAgent } from "@/lib/omniAgentsApi";

/** The agent whose own board *projectId* is, from the agents list the nav already loads; null until it arrives or for a project's board. */
export function useBoardAgent(projectId: string): OmniAgent | null {
  const { data } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    select: (agents) =>
      agents.find((agent) => agent.project_id === projectId || agent.id === projectId) ?? null,
  });
  return data ?? null;
}
