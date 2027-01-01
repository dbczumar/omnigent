import type { GlobalTask } from "@/lib/globalTasksApi";

/**
 * The agent a task row names: the one that has the task now. A hand-off's receiver has it;
 * otherwise the task's own agent does. Every list reads it here, so a task names one agent.
 */
export function currentAgentOf(task: GlobalTask): {
  id: string | null;
  name: string | null;
  icon: string | null | undefined;
  builtin: string | null | undefined;
} {
  const handedTo = task.hand_off;
  if (handedTo) {
    return {
      id: handedTo.agent_id ?? null,
      name: handedTo.agent || null,
      icon: handedTo.agent_icon,
      builtin: handedTo.agent_builtin,
    };
  }
  return {
    id: task.agent_id ?? null,
    name: task.agent ?? null,
    icon: task.agent_icon,
    builtin: task.agent_builtin,
  };
}
