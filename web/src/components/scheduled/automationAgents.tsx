// The agents an automation can be aimed at: the list the New automation picker offers,
// the agent's name and icon on automation rows and pages, and the Manager-only lock on
// a shared agent's automations.

import { useQuery } from "@tanstack/react-query";
import { BotIcon } from "lucide-react";
import starfishIcon from "@/assets/omnigent-starfish-icon.png";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { listOmniAgents, OMNI_AGENTS_QUERY_KEY, type OmniAgent } from "@/lib/omniAgentsApi";
import type { ScheduledTask } from "@/lib/scheduledTasksApi";
import { cn } from "@/lib/utils";
import { retryTransientErrors } from "@/lib/queryRetry";

export interface AutomationAgent {
  id: string;
  name: string;
  builtin: string | null;
  /** The agent's own avatar, as the sidebar shows it. */
  icon?: string | null;
  owner?: OmniAgent["owner"];
  managers?: OmniAgent["managers"];
}

/**
 * Omni first, then the viewer's agents. A server without agents fails the read (no
 * retry), which leaves `data` undefined and the modal on today's pickers.
 */
export function useAutomationAgents(enabled: boolean) {
  return useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    // Only an agent's owner and Managers can aim automations at it.
    select: (agents): AutomationAgent[] =>
      agents
        .filter((agent) => agent.access !== "editor")
        .map((agent) => ({
          id: agent.id,
          name: agent.name,
          builtin: agent.builtin,
          icon: agent.icon,
          owner: agent.owner,
          managers: agent.managers,
        })),
    enabled,
    staleTime: 30_000,
    retry: retryTransientErrors,
  });
}

/**
 * The agents with the caller's most recently made or changed automations first, newest
 * first, then the rest in the server's order (Omni first, then the caller's agents).
 */
export function recentFirstAgents<Agent extends Pick<AutomationAgent, "id">>(
  agents: readonly Agent[],
  tasks: readonly Pick<ScheduledTask, "omniAgentId" | "createdAt" | "updatedAt">[] | undefined,
): Agent[] {
  const lastUsed = new Map<string, number>();
  for (const task of tasks ?? []) {
    if (!task.omniAgentId) continue;
    const at = Math.max(task.createdAt, task.updatedAt);
    lastUsed.set(task.omniAgentId, Math.max(at, lastUsed.get(task.omniAgentId) ?? at));
  }
  // Array.prototype.sort is stable, so agents without automations keep the server's order.
  return [...agents].sort((a, b) => (lastUsed.get(b.id) ?? -1) - (lastUsed.get(a.id) ?? -1));
}

/**
 * The agent's mark, as in the sidebar: Omni's starfish, else its own avatar. An automation
 * row's agent carries no avatar, so it gets a plain bot.
 */
export function AutomationAgentIcon({
  agent,
  className,
  size = 14,
}: {
  agent: Pick<AutomationAgent, "builtin" | "icon">;
  className?: string;
  /** Pixel size of a pixel avatar; match it to *className*'s size. */
  size?: number;
}) {
  if (agent.builtin === "omni") {
    return <img src={starfishIcon} alt="" className={cn("size-3.5 shrink-0", className)} />;
  }
  if (agent.icon) {
    return (
      <AgentAvatar
        icon={agent.icon}
        builtin={agent.builtin}
        size={size}
        className={cn("size-3.5", className)}
      />
    );
  }
  return (
    <BotIcon
      aria-hidden="true"
      data-testid="automation-agent-bot"
      className={cn("size-3.5 shrink-0 text-muted-foreground", className)}
    />
  );
}

/**
 * "· <icon> Omni" after an automation's schedule line; nothing for other automations.
 * `truncate` ends a name too long for its container with an ellipsis instead of wrapping it.
 */
export function AutomationAgentSuffix({
  task,
  truncate = false,
}: {
  task: Pick<ScheduledTask, "omniAgent">;
  truncate?: boolean;
}) {
  const agent = task.omniAgent;
  if (!agent) return null;
  return (
    <>
      {" · "}
      <span
        className={cn("inline-flex items-center gap-1 align-middle", truncate && "min-w-0")}
        data-testid="task-agent"
        data-agent-id={agent.id}
      >
        <AutomationAgentIcon agent={agent} />
        {truncate ? <span className="truncate">{agent.name}</span> : agent.name}
      </span>
    </>
  );
}

/**
 * Why the viewer can't change this automation: it belongs to a shared agent they don't
 * manage. `null` when nothing locks it this way.
 */
export function agentManagerLock(task: Pick<ScheduledTask, "omniAgent">): string | null {
  const agent = task.omniAgent;
  if (!agent || agent.canManage) return null;
  return "Only the agent's Managers can change its automations.";
}
