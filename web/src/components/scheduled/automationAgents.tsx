// The agents an automation can be aimed at: the list the New automation picker offers,
// the agent's name and icon on automation rows and pages, and the Manager-only lock on
// a shared agent's automations.

import { useQuery } from "@tanstack/react-query";
import { OttoIcon } from "@/components/icons/OttoIcon";
import { authenticatedFetch } from "@/lib/identity";
import type { ScheduledTask } from "@/lib/scheduledTasksApi";
import { cn } from "@/lib/utils";

export interface AutomationAgent {
  id: string;
  name: string;
  builtin: string | null;
}

export const AUTOMATION_AGENTS_QUERY_KEY = ["omni-agents", "list"] as const;

/** Mine and shared with me, Omni first; `[]` on a server without agents. */
export async function listAutomationAgents(): Promise<AutomationAgent[]> {
  const res = await authenticatedFetch("/v1/omni-agents");
  if (res.status === 404) return [];
  if (!res.ok) throw new Error(`Couldn't load agents (${res.status}).`);
  const body = (await res.json()) as {
    data?: { id: string; name: string; builtin?: string | null }[];
  };
  return (body.data ?? []).map((agent) => ({
    id: agent.id,
    name: agent.name,
    builtin: agent.builtin ?? null,
  }));
}

export function useAutomationAgents(enabled: boolean) {
  return useQuery({
    queryKey: AUTOMATION_AGENTS_QUERY_KEY,
    queryFn: listAutomationAgents,
    enabled,
    staleTime: 60_000,
    retry: false,
  });
}

/** The agent's mark: Omni's starfish, else its initial. */
export function AutomationAgentIcon({
  agent,
  className,
}: {
  agent: Pick<AutomationAgent, "name" | "builtin">;
  className?: string;
}) {
  if (agent.builtin === "omni") {
    return <OttoIcon className={cn("size-3.5 shrink-0", className)} />;
  }
  return (
    <span
      aria-hidden="true"
      className={cn(
        "inline-flex size-3.5 shrink-0 items-center justify-center rounded-[3px] bg-sky-600 text-[9px] font-semibold text-white",
        className,
      )}
    >
      {agent.name.trim().charAt(0).toUpperCase() || "A"}
    </span>
  );
}

/** "· <icon> Omni" after an automation's schedule line; nothing for other automations. */
export function AutomationAgentSuffix({ task }: { task: Pick<ScheduledTask, "omniAgent"> }) {
  const agent = task.omniAgent;
  if (!agent) return null;
  return (
    <>
      {" · "}
      <span
        className="inline-flex items-center gap-1 align-middle"
        data-testid="task-agent"
        data-agent-id={agent.id}
      >
        <AutomationAgentIcon agent={agent} />
        {agent.name}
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
