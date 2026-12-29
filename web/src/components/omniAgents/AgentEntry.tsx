// An agent's entry wherever people find or pick agents: who owns and manages it, and
// what its board shows it did this month.

import type { ReactNode } from "react";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import { useViewerId } from "@/hooks/useViewerId";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { personLabel } from "@/projectHome/factoryTicketLabels";
import { cn } from "@/lib/utils";

export interface AgentEntryFields {
  owner?: OmniAgent["owner"];
  managers?: OmniAgent["managers"];
  activity?: OmniAgent["activity"];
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

/** The one-line entry pickers show under an agent's name. */
export function agentEntryLine(agent: AgentEntryFields, viewerId: string | null): string {
  // Omni is everyone's own; naming its owner says nothing.
  const { owner, managers } =
    agent.builtin === "omni" ? { owner: null, managers: null } : agentPeople(agent, viewerId);
  return [owner, managers && `Managers: ${managers}`, agent.activity?.summary]
    .filter(Boolean)
    .join(" · ");
}

export function AgentEntryLine({
  agent,
  className,
  testId,
}: {
  /** Nothing shows until the entry has loaded. */
  agent: AgentEntryFields | undefined;
  className?: string;
  testId?: string;
}) {
  const viewerId = useViewerId();
  const line = agent ? agentEntryLine(agent, viewerId) : "";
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

/** The agent's entry, shown when its nav row is hovered or focused. */
export function AgentEntryHoverCard({
  agent,
  testId,
  children,
}: {
  agent: Pick<OmniAgent, "name" | "description"> & AgentEntryFields;
  testId: string;
  children: ReactNode;
}) {
  const viewerId = useViewerId();
  const { owner, managers } = agentPeople(agent, viewerId);
  return (
    <HoverCard openDelay={400} closeDelay={100}>
      <HoverCardTrigger asChild>{children}</HoverCardTrigger>
      <HoverCardContent side="right" align="start" className="w-72" data-testid={testId}>
        <div className="flex flex-col gap-1.5">
          <div className="font-medium text-foreground">{agent.name}</div>
          {agent.description && (
            <p className="line-clamp-3 text-muted-foreground">{agent.description}</p>
          )}
          {agent.builtin !== "omni" && (owner || managers) && (
            <dl className="grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5 text-xs">
              {owner && (
                <>
                  <dt className="text-muted-foreground">Owner</dt>
                  <dd className="min-w-0 truncate">{owner}</dd>
                </>
              )}
              {managers && (
                <>
                  <dt className="text-muted-foreground">Managers</dt>
                  <dd className="min-w-0 truncate">{managers}</dd>
                </>
              )}
            </dl>
          )}
          {agent.activity && (
            <div className="text-xs text-muted-foreground" data-testid={`${testId}-activity`}>
              {agent.activity.summary}
            </div>
          )}
        </div>
      </HoverCardContent>
    </HoverCard>
  );
}
