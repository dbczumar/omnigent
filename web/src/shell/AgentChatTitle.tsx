import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { AgentHoverCard } from "@/components/omniAgents/AgentHoverCard";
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
  return (
    <AgentTitleLayout
      name={agent.name}
      description={agent.description.trim()}
      scope={agentScopeLabel(agent)}
      compact={compact}
      hoverAgent={agent}
      avatar={
        <AgentAvatar icon={agent.icon} builtin={agent.builtin} size={16} className="size-4" />
      }
    />
  );
}

/** The same title for an agent the viewer is about to make, which is theirs alone. */
export function NewAgentChatTitle({
  name,
  avatar,
  compact = false,
}: {
  name: string;
  avatar: ReactNode;
  compact?: boolean;
}) {
  return (
    <AgentTitleLayout
      name={name}
      description=""
      scope={agentScopeLabel({ access: "owner", owner: null })}
      compact={compact}
      avatar={avatar}
    />
  );
}

function AgentTitleLayout({
  name,
  description,
  scope,
  compact,
  avatar,
  hoverAgent,
}: {
  name: string;
  description: string;
  scope: string;
  compact: boolean;
  avatar: ReactNode;
  /** The agent whose card opens from the icon; one not made yet has no card. */
  hoverAgent?: OmniAgent;
}) {
  // On the text only: over the icon the browser's tooltip would sit on top of the agent's card.
  const fullTitle = [name, description, scope].filter(Boolean).join(" · ");
  const iconSpan = (
    <span data-testid="agent-chat-title-icon" className={cn("shrink-0", !compact && "md:hidden")}>
      {avatar}
    </span>
  );
  return (
    <span data-testid="agent-chat-title" className="flex min-w-0 items-center gap-1.5 text-ui">
      {/* Wide windows show the agent in the orb on the header's edge instead. */}
      {hoverAgent ? (
        // The orb is hidden on a phone, so its card opens from the icon there.
        <AgentHoverCard agent={hoverAgent} testId="agent-title-card" side="bottom" tapToOpen>
          {iconSpan}
        </AgentHoverCard>
      ) : (
        iconSpan
      )}
      <span
        className={cn("font-semibold text-foreground", compact ? "min-w-0 truncate" : "shrink-0")}
        title={fullTitle}
      >
        {name}
      </span>
      {!compact && (
        <span className="min-w-0 truncate text-muted-foreground" title={fullTitle}>
          {description && <>· {description} </>}· {scope}
        </span>
      )}
    </span>
  );
}
