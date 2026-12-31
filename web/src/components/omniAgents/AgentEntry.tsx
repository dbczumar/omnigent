// An agent's entry wherever people find or pick agents: who owns and manages it.

import { useViewerId } from "@/hooks/useViewerId";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { personLabel } from "@/projectHome/factoryTicketLabels";
import { cn } from "@/lib/utils";

export interface AgentEntryFields {
  owner?: OmniAgent["owner"];
  managers?: OmniAgent["managers"];
  builtin: OmniAgent["builtin"];
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** "Alice Smith" or "You", then "Managers: Bob, you"; null when nobody is named. */
export function agentPeople(
  agent: AgentEntryFields,
  viewerId: string | null,
): { owner: string | null; managers: string | null } {
  const owner = agent.owner ? capitalize(personLabel(agent.owner, viewerId)) : null;
  const managers = (agent.managers ?? []).map((id) => personLabel(id, viewerId));
  return { owner, managers: managers.length > 0 ? managers.join(", ") : null };
}

/**
 * The one-line entry pickers show under an agent's name. With `hideViewerOwner`, the viewer's
 * own agents don't say "You": in a list that is mostly theirs, only other owners tell rows apart.
 */
export function agentEntryLine(
  agent: AgentEntryFields,
  viewerId: string | null,
  { hideViewerOwner = false }: { hideViewerOwner?: boolean } = {},
): string {
  // Omni is everyone's own; naming its owner says nothing.
  const { owner, managers } =
    agent.builtin === "omni" ? { owner: null, managers: null } : agentPeople(agent, viewerId);
  const ownOwner = hideViewerOwner && viewerId !== null && agent.owner === viewerId;
  return [ownOwner ? null : owner, managers && `Managers: ${managers}`].filter(Boolean).join(" · ");
}

export function AgentEntryLine({
  agent,
  className,
  hideViewerOwner,
  testId,
}: {
  /** Nothing shows until the entry has loaded. */
  agent: AgentEntryFields | undefined;
  className?: string;
  hideViewerOwner?: boolean;
  testId?: string;
}) {
  const viewerId = useViewerId();
  const line = agent ? agentEntryLine(agent, viewerId, { hideViewerOwner }) : "";
  if (!line) return null;
  return (
    <span
      data-testid={testId}
      className={cn("line-clamp-2 text-xs text-muted-foreground", className)}
    >
      {line}
    </span>
  );
}
