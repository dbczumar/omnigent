import { QueryClient, QueryClientContext, skipToken, useQuery } from "@tanstack/react-query";
import { useContext } from "react";
import { OMNI_AGENT_THREAD_LABEL } from "@/lib/omniAgentsApi";
import type { Session } from "@/lib/types";

// Read by isolated renders with no QueryClientProvider; it never fetches.
const NO_QUERY_CLIENT = new QueryClient();

/** Whether the chat is an Omni Agent thread, from the cached session snapshot (no fetch). */
export function useIsOmniAgentThread(conversationId: string | null): boolean {
  const queryClient = useContext(QueryClientContext) ?? NO_QUERY_CLIENT;
  // The `useSession` cache key; `skipToken` reads what's there without fetching.
  const { data } = useQuery<Session>(
    { queryKey: ["session", conversationId], queryFn: skipToken },
    queryClient,
  );
  return Boolean(data?.labels?.[OMNI_AGENT_THREAD_LABEL]);
}
