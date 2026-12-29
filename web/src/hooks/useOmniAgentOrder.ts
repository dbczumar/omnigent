import { useMutation, useQueryClient } from "@tanstack/react-query";
import { showToast } from "@/components/ui/toast";
import { OMNI_AGENTS_QUERY_KEY, type OmniAgent, saveOmniAgentOrder } from "@/lib/omniAgentsApi";

export const OMNI_AGENT_ORDER_MUTATION_KEY = ["omni-agent-order"] as const;

/** Save the agents' order, showing it at once and restoring the old one if the save fails. */
export function useSaveOmniAgentOrder() {
  const client = useQueryClient();
  return useMutation({
    mutationKey: OMNI_AGENT_ORDER_MUTATION_KEY,
    mutationFn: (ordered: OmniAgent[]) => saveOmniAgentOrder(ordered.map((agent) => agent.id)),
    onMutate: async (ordered) => {
      await client.cancelQueries({ queryKey: OMNI_AGENTS_QUERY_KEY, exact: true });
      const previous = client.getQueryData<OmniAgent[]>(OMNI_AGENTS_QUERY_KEY);
      if (previous) {
        const rank = new Map(ordered.map((agent, index) => [agent.id, index]));
        const ranked = previous.filter((agent) => rank.has(agent.id));
        ranked.sort((a, b) => rank.get(a.id)! - rank.get(b.id)!);
        let next = 0;
        client.setQueryData(
          OMNI_AGENTS_QUERY_KEY,
          previous.map((agent) => (rank.has(agent.id) ? ranked[next++] : agent)),
        );
      }
      return { previous };
    },
    onError: (_error, _ordered, context) => {
      if (context?.previous) client.setQueryData(OMNI_AGENTS_QUERY_KEY, context.previous);
      showToast("Couldn't save agent order", { duration: 0 });
    },
    onSettled: () => client.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY, exact: true }),
  });
}
