import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { OMNI_AGENTS_QUERY_KEY, type OmniAgent, updateOmniAgent } from "@/lib/omniAgentsApi";
import { useLocation, useRebasePath, useReplaceSearchParams } from "@/lib/routing";

/** The server's limit on an agent's name. */
export const AGENT_NAME_MAX_CHARS = 120;

/** Renames an agent and shows the new name in the nav and its chat's header at once. */
export function useRenameAgent() {
  const queryClient = useQueryClient();
  const location = useLocation();
  const home = useRebasePath()("/");
  const replaceSearchParams = useReplaceSearchParams();
  return useMutation({
    mutationFn: ({ agent, name }: { agent: Pick<OmniAgent, "id" | "name">; name: string }) =>
      updateOmniAgent(agent.id, { name }),
    onSuccess: (updated, { agent: renamed }) => {
      queryClient.setQueryData<OmniAgent[]>(OMNI_AGENTS_QUERY_KEY, (agents) =>
        agents?.map((agent) =>
          agent.id === updated.id ? { ...agent, name: updated.name } : agent,
        ),
      );
      void queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
      // The composer and an agent's landing page read its name from the projects list.
      void queryClient.invalidateQueries({ queryKey: ["projects"] });
      // Before its thread exists an owned agent's page is named by the agent's name
      // (agentDestination), so it follows the rename or the next message would start a new
      // project under the old name.
      const params = new URLSearchParams(location.search);
      const onHome = location.pathname === home || `${location.pathname}/` === home;
      if (onHome && !params.has("agent") && params.get("project") === renamed.name) {
        params.set("project", updated.name);
        void replaceSearchParams(params);
      }
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : String(err)),
  });
}
