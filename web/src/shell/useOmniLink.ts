import { useQuery } from "@tanstack/react-query";
import { getOmniAgentThread, listOmniAgents, OMNI_AGENTS_QUERY_KEY } from "@/lib/omniAgentsApi";
import { agentDestination } from "./AgentsSection";

/**
 * Where the sidebar logo goes: the viewer's thread with the built-in Omni, or a
 * new chat in its project before the thread exists. Null until Omni is listed.
 */
export function useOmniLink(): { to: string } | null {
  // Same key and loader as the Agents section, so both share one request.
  const { data: agents } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
  });
  const omni = agents?.find((agent) => agent.builtin === "omni") ?? null;
  const { data: thread } = useQuery({
    queryKey: [...OMNI_AGENTS_QUERY_KEY, "thread", omni?.id],
    queryFn: () => getOmniAgentThread(omni!.id),
    enabled: omni !== null,
    staleTime: 30_000,
  });
  if (!omni) return null;
  return { to: agentDestination(omni, thread?.conversation_id ?? null) };
}
