import { useQuery } from "@tanstack/react-query";
import { BotIcon } from "lucide-react";
import starfishIcon from "@/assets/omnigent-starfish-icon.png";
import { cn } from "@/lib/utils";
import { listOmniAgents, OMNI_AGENTS_QUERY_KEY, type OmniAgent } from "@/lib/omniAgentsApi";

/** Who can see an agent's thread, as its header words it. */
export function agentScopeLabel(agent: Pick<OmniAgent, "access" | "owner">): string {
  // Sharing an agent isn't built yet, so an agent the viewer owns is theirs alone.
  if (agent.access === undefined || agent.access === "owner") return "private to you";
  return agent.owner ? `shared with you by ${agent.owner}` : "shared with you";
}

/** The agent behind a thread, from the Agents nav's list; undefined until it loads or if absent. */
export function useOmniAgent(agentId: string | null): OmniAgent | undefined {
  const { data } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
    enabled: agentId !== null,
  });
  return agentId === null ? undefined : data?.find((agent) => agent.id === agentId);
}

/**
 * An agent thread's header title, "<icon> Name · description · scope". The thread is
 * the viewer's one ongoing chat with the agent, so the agent stands in for a session title.
 */
export function AgentChatTitle({
  agent,
  compact = false,
}: {
  agent: OmniAgent;
  /** Just the icon and name, truncating, for a phone header beside other controls. */
  compact?: boolean;
}) {
  const description = agent.description.trim();
  return (
    <span
      data-testid="agent-chat-title"
      className="flex min-w-0 items-center gap-1.5 text-ui"
      title={[agent.name, description, agentScopeLabel(agent)].filter(Boolean).join(" · ")}
    >
      {agent.icon === "starfish" ? (
        <img src={starfishIcon} alt="" className="size-4 shrink-0" />
      ) : (
        <BotIcon aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
      )}
      <span
        className={cn("font-semibold text-foreground", compact ? "min-w-0 truncate" : "shrink-0")}
      >
        {agent.name}
      </span>
      {!compact && (
        <span className="min-w-0 truncate text-muted-foreground">
          {description && <>· {description} </>}· {agentScopeLabel(agent)}
        </span>
      )}
    </span>
  );
}
