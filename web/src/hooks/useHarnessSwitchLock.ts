import { QueryClient, QueryClientContext, skipToken, useQuery } from "@tanstack/react-query";
import { useContext } from "react";
import { listOmniAgents, OMNI_AGENTS_QUERY_KEY } from "@/lib/omniAgentsApi";
import type { Session } from "@/lib/types";

/** Why the harness row is locked in a shared agent's thread; the server refuses the switch too. */
export const HARNESS_MANAGERS_ONLY_REASON = "Only Managers can change the harness";

// Read by isolated renders with no QueryClientProvider; it never fetches.
const NO_QUERY_CLIENT = new QueryClient();

/**
 * Why the viewer can't switch this chat's harness, or null when they can. In a chat that
 * belongs to a shared agent, only the agent's owner and Managers may; anywhere else the
 * chat's owner may, as before.
 */
export function useHarnessSwitchLockedReason(conversationId: string | null): string | null {
  const queryClient = useContext(QueryClientContext) ?? NO_QUERY_CLIENT;
  // The `useSession` cache key; `skipToken` reads what's there without fetching.
  const { data: session } = useQuery<Session>(
    { queryKey: ["session", conversationId], queryFn: skipToken },
    queryClient,
  );
  const projectId = session?.projectId ?? null;
  const { data: access } = useQuery(
    {
      queryKey: OMNI_AGENTS_QUERY_KEY,
      queryFn: ({ signal }) => listOmniAgents(signal),
      enabled: projectId !== null,
      select: (agents) =>
        agents.find((agent) => agent.project_id === projectId || agent.id === projectId)?.access,
    },
    queryClient,
  );
  return access === "editor" || access === "viewer" ? HARNESS_MANAGERS_ONLY_REASON : null;
}
