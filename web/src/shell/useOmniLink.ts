import { useQuery, useQueryClient } from "@tanstack/react-query";
import { getOmniAgentThread, listOmniAgents, OMNI_AGENTS_QUERY_KEY } from "@/lib/omniAgentsApi";
import { agentDestination } from "./AgentsSection";

/**
 * Where the sidebar logo goes: the viewer's thread with the built-in Omni, or a
 * new chat in its project before the thread exists. Null until Omni is listed.
 * `to` is the cached guess for the link's href; `resolve` re-reads the thread so
 * a click lands on one made or replaced since, as the Agents row does.
 */
export function useOmniLink(): { to: string; resolve: () => Promise<string> } | null {
  const queryClient = useQueryClient();
  // Same key and loader as the Agents section, so both share one request.
  const { data: agents } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
  });
  const omni = agents?.find((agent) => agent.builtin === "omni") ?? null;
  const threadKey = [...OMNI_AGENTS_QUERY_KEY, "thread", omni?.id];
  const { data: thread } = useQuery({
    queryKey: threadKey,
    queryFn: () => getOmniAgentThread(omni!.id),
    enabled: omni !== null,
    staleTime: 30_000,
  });
  if (!omni) return null;
  const resolve = async () => {
    let conversationId: string | null = null;
    try {
      const fresh = await queryClient.fetchQuery({
        queryKey: threadKey,
        queryFn: () => getOmniAgentThread(omni.id),
        staleTime: 0,
      });
      conversationId = fresh.conversation_id;
    } catch {
      // No thread to show; a new chat in Omni's project starts one.
    }
    return agentDestination(omni, conversationId);
  };
  return { to: agentDestination(omni, thread?.conversation_id ?? null), resolve };
}
