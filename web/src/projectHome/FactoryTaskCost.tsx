// A task's cost on its ticket: its own sessions plus those of the tickets working on it,
// from the agent's spend. Only a task ticket on an agent's board has one, and only its
// owner and Managers can read it; for anyone else the row isn't there.
import { useQuery } from "@tanstack/react-query";
import {
  OMNI_TASK_LABEL,
  formatUsd,
  getOmniAgentSpend,
  omniAgentSpendQueryKey,
} from "@/lib/omniAgentsApi";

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
    retry: false,
  });
  const tasks = spend.data?.tasks;
  if (!isTask || tasks?.status !== "ready") return null;
  return (
    <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
      <dt className="text-muted-foreground">Cost</dt>
      <dd
        data-testid="factory-ticket-task-cost"
        title={`Approximate: this task's sessions and its tickets' over the last ${tasks.days} days.`}
      >
        {formatUsd(tasks.by_task[ticketId] ?? 0)}
      </dd>
    </div>
  );
}
