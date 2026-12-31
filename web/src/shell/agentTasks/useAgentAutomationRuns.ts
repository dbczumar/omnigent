import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { SCHEDULED_TASKS_KEY } from "@/hooks/useScheduledTasks";
import { listScheduledTasks } from "@/lib/scheduledTasksApi";
import { automationsOfAgent, isAutomationRunning } from "@/shell/agentTasks/agentActivity";

/**
 * The ids of the agents with an automation whose run is going, for the sidebar's spinners. It
 * uses the chat tray's test over the caller's own automations; ones shared into a project aren't
 * read here. The list is refreshed by the
 * server's automations_changed push, which the session updates stream invalidates, so this
 * query has no timer of its own; it is a separate observer, so it doesn't poll like the
 * Automations page does.
 */
export function useAgentsWithRunningAutomation(
  agents: readonly { id: string; project_id: string }[],
): ReadonlySet<string> {
  const { data } = useQuery({
    queryKey: SCHEDULED_TASKS_KEY,
    queryFn: listScheduledTasks,
    enabled: agents.length > 0,
    staleTime: 30_000,
  });
  return useMemo(() => {
    const ids = new Set<string>();
    if (!data) return ids;
    for (const agent of agents) {
      if (automationsOfAgent(agent.project_id, data).some(isAutomationRunning)) ids.add(agent.id);
    }
    return ids;
  }, [agents, data]);
}
