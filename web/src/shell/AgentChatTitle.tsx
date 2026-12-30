import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { AgentHoverCard } from "@/components/omniAgents/AgentHoverCard";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { AGENT_NAME_MAX_CHARS, useRenameAgent } from "@/components/omniAgents/useRenameAgent";
import { cn } from "@/lib/utils";
import { InlineRenameInput } from "./InlineRenameInput";
import { listOmniAgents, OMNI_AGENTS_QUERY_KEY, type OmniAgent } from "@/lib/omniAgentsApi";

/** Who can see an agent's thread, as its header words it. */
export function agentScopeLabel(agent: Pick<OmniAgent, "access" | "owner">): string {
  // Sharing an agent isn't built yet, so an agent the viewer owns is theirs alone.
  if (agent.access === undefined || agent.access === "owner") return "private to you";
  return agent.owner ? `shared with you by ${agent.owner}` : "shared with you";
}

/** How often a thread rereads the agents list while its agent still has its placeholder name. */
export const UNNAMED_AGENT_REFETCH_MS = 2_000;
/** The first send creates the agent and names it, so a name that hasn't come by now won't soon. */
export const UNNAMED_AGENT_REFETCH_WINDOW_S = 120;

function awaitingName(agent: OmniAgent): boolean {
  return (
    agent.unnamed === true && Date.now() / 1000 - agent.created_at < UNNAMED_AGENT_REFETCH_WINDOW_S
  );
}

/** The agent behind a thread, from the Agents nav's list; undefined until it loads or if absent. */
export function useOmniAgent(agentId: string | null): OmniAgent | undefined {
  const { data } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    staleTime: 30_000,
    enabled: agentId !== null,
    // The rename's push reaches only update streams on the replica that ran the
    // agent's naming call, so the header can't wait for it.
    refetchInterval: (query) =>
      query.state.data?.some((agent) => agent.id === agentId && awaitingName(agent))
        ? UNNAMED_AGENT_REFETCH_MS
        : false,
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
  renamable = false,
}: {
  agent: OmniAgent;
  /** Just the icon and name, truncating, for a phone header beside other controls. */
  compact?: boolean;
  /** Clicking the name renames the agent, as clicking a session's title renames it. */
  renamable?: boolean;
}) {
  return (
    <AgentTitleLayout
      name={agent.name}
      renameAgent={renamable ? agent : undefined}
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
  renameAgent,
}: {
  name: string;
  description: string;
  scope: string;
  compact: boolean;
  avatar: ReactNode;
  /** The agent whose card opens from the icon; one not made yet has no card. */
  hoverAgent?: OmniAgent;
  renameAgent?: OmniAgent;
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
      {renameAgent ? (
        <AgentNameRename agent={renameAgent} />
      ) : (
        <span
          className={cn("font-semibold text-foreground", compact ? "min-w-0 truncate" : "shrink-0")}
          title={fullTitle}
        >
          {name}
        </span>
      )}
      {!compact && (
        <span className="min-w-0 truncate text-muted-foreground" title={fullTitle}>
          {description && <>· {description} </>}· {scope}
        </span>
      )}
    </span>
  );
}

/** The agent's name as a click-to-rename control, like a session's breadcrumb title. */
function AgentNameRename({ agent }: { agent: OmniAgent }) {
  const rename = useRenameAgent();
  const [editing, setEditing] = useState(false);
  if (!editing) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <button
            type="button"
            data-testid="agent-chat-title-name"
            onClick={() => setEditing(true)}
            className="shrink-0 cursor-pointer rounded text-left font-semibold text-foreground hover:underline focus-visible:underline focus-visible:outline-none"
          >
            {agent.name}
          </button>
        </TooltipTrigger>
        <TooltipContent side="bottom">Rename</TooltipContent>
      </Tooltip>
    );
  }
  return (
    <InlineRenameInput
      initialValue={agent.name}
      ariaLabel="Agent name"
      testId="agent-chat-title-input"
      maxLength={AGENT_NAME_MAX_CHARS}
      disabled={rename.isPending}
      onCommit={(next) => {
        const trimmed = next.trim();
        if (trimmed && trimmed !== agent.name) rename.mutate({ agent, name: trimmed });
        setEditing(false);
      }}
      onCancel={() => setEditing(false)}
      className={cn(
        "min-w-0 w-56 max-w-full truncate rounded-sm bg-transparent px-1 -mx-1 py-0 font-semibold",
        "text-foreground outline-none focus-visible:ring-1 focus-visible:ring-ring/60",
      )}
    />
  );
}
