import { useMutation, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { OMNI_AGENTS_QUERY_KEY, type OmniAgent, updateOmniAgent } from "@/lib/omniAgentsApi";
import { cn } from "@/lib/utils";
import { AGENT_AVATARS } from "@/shell/newSessionHome/pixelAvatarPool";

/** Every avatar an agent other than Omni can have, in the server's order. */
export const AGENT_ICON_NAMES: readonly string[] = Object.keys(AGENT_AVATARS);

/** A grid of the agent avatars the nav shows; the current one reads as pressed. */
export function AgentIconPalette({
  value,
  onPick,
  testId = "agent-icon-palette",
}: {
  value: string | null | undefined;
  onPick: (icon: string) => void;
  testId?: string;
}) {
  return (
    <div
      role="group"
      aria-label="Agent icon"
      data-testid={testId}
      className="grid max-h-72 grid-cols-7 gap-1 overflow-y-auto p-1"
    >
      {AGENT_ICON_NAMES.map((icon) => (
        <button
          key={icon}
          type="button"
          aria-label={icon}
          aria-pressed={icon === value}
          data-testid={`${testId}-${icon}`}
          onClick={() => onPick(icon)}
          className={cn(
            "flex size-9 cursor-pointer items-center justify-center rounded-md transition-colors hover:bg-accent",
            icon === value && "bg-accent ring-1 ring-ring",
          )}
        >
          <AgentAvatar icon={icon} size={24} className="size-6" />
        </button>
      ))}
    </div>
  );
}

/** Saves an agent's new icon; the nav, chat and hover card reread it from the agents list. */
export function useChangeAgentIcon() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ agent, icon }: { agent: Pick<OmniAgent, "id">; icon: string }) =>
      updateOmniAgent(agent.id, { icon }),
    onSuccess: (updated) => {
      queryClient.setQueryData<OmniAgent[]>(OMNI_AGENTS_QUERY_KEY, (agents) =>
        agents?.map((agent) =>
          agent.id === updated.id ? { ...agent, icon: updated.icon } : agent,
        ),
      );
      void queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
    },
    onError: (err) => toast.error(err instanceof Error ? err.message : String(err)),
  });
}
