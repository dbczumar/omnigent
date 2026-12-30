import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { useNavigate } from "@/lib/routing";
import {
  DELETED_OMNI_AGENTS_QUERY_KEY,
  OMNI_AGENTS_QUERY_KEY,
  deleteOmniAgent,
  restoreOmniAgent,
  type OmniAgent,
} from "@/lib/omniAgentsApi";

/** Settings › Archived, open on its Agents tab. */
export const ARCHIVED_AGENTS_PATH = "/settings/archived?tab=agents";

/**
 * Archive and unarchive an agent with everything it owns. Archiving shows the same
 * Undo toast an archived session gets.
 */
export function useArchiveAgent(): {
  archive: (agent: OmniAgent) => Promise<boolean>;
  unarchive: (agent: OmniAgent) => Promise<boolean>;
} {
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  const refresh = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY }),
      queryClient.invalidateQueries({ queryKey: DELETED_OMNI_AGENTS_QUERY_KEY }),
      queryClient.invalidateQueries({ queryKey: ["projects"] }),
      queryClient.invalidateQueries({ queryKey: ["conversations"] }),
    ]);

  const unarchive = async (agent: OmniAgent): Promise<boolean> => {
    try {
      await restoreOmniAgent(agent.id);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
      return false;
    }
    await refresh();
    return true;
  };

  const archive = async (agent: OmniAgent): Promise<boolean> => {
    try {
      await deleteOmniAgent(agent.id);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
      return false;
    }
    await refresh();
    toast(`Archived ${agent.name}`, {
      action: { label: "Undo", onClick: () => void unarchive(agent) },
      cancel: { label: "View archived", onClick: () => navigate(ARCHIVED_AGENTS_PATH) },
      closeButton: true,
      testId: "archive-agent-toast",
    });
    return true;
  };

  return { archive, unarchive };
}
