// A task's cost on its ticket: its own sessions plus those of the tickets working on it,
// from the agent's spend, then what other agents paid for its milestones on their boards. Only a task ticket on an agent's board has one, and only its
// owner and Managers can read it; for anyone else the row isn't there.
import { useQuery } from "@tanstack/react-query";
import {
  OMNI_TASK_LABEL,
  formatUsd,
  getOmniAgentSpend,
  omniAgentSpendQueryKey,
  paidByLine,
} from "@/lib/omniAgentsApi";
import { retryTransientErrors } from "@/lib/queryRetry";

export function FactoryTaskCost({
  projectId,
  ticketId,
  labels,
}: {
  projectId: string;
  ticketId: string;
  labels: { key: string }[];
}) {
  const isTask = labels.some((label) => label.key === OMNI_TASK_LABEL);
  const spend = useQuery({
    queryKey: omniAgentSpendQueryKey(projectId),
    queryFn: ({ signal }) => getOmniAgentSpend(projectId, signal),
    enabled: isTask,
    retry: retryTransientErrors,
  });
  const tasks = spend.data?.tasks;
  const paidBy = tasks?.via?.[ticketId] ?? [];
  if (!isTask || !tasks || (tasks.status !== "ready" && paidBy.length === 0)) return null;
  return (
    <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
      <dt className="text-muted-foreground">Cost</dt>
      <dd
        data-testid="factory-ticket-task-cost"
        title={`Approximate: this task's sessions and its tickets' over the last ${tasks.days} days.`}
      >
        {tasks.status === "ready" && formatUsd(tasks.by_task[ticketId] ?? 0)}
        {paidBy.map((paid) => (
          <span
            key={paid.agent_id}
            className="block text-muted-foreground"
            data-testid={`factory-ticket-task-cost-by-${paid.agent_id}`}
            title={`Charged to ${paid.agent_name}'s spend, not this agent's.`}
          >
            {paidByLine(paid)}
          </span>
        ))}
      </dd>
    </div>
  );
}
