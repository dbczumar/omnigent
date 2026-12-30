// A task's cost on its ticket: its own sessions plus those of the tickets working on it,
// from the agent's spend, then what other agents paid for its sub-tasks on their boards. Only a task ticket on an agent's board has one, and only its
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
import { BUDGET_LABEL } from "./factoryTicketLabels";

// A refusal means the viewer may not see spend, which asking again won't change.
function useAgentSpendRead(projectId: string, enabled: boolean) {
  return useQuery({
    queryKey: omniAgentSpendQueryKey(projectId),
    queryFn: ({ signal }) => getOmniAgentSpend(projectId, signal),
    enabled,
    retry: retryTransientErrors,
  });
}

export function FactoryTaskCost({
  projectId,
  ticketId,
  labels,
}: {
  projectId: string;
  ticketId: string;
  labels: { key: string }[];
}) {
  // A spend-limit notice is a system item: nothing is spent on it, so it has no cost.
  const isTask =
    labels.some((label) => label.key === OMNI_TASK_LABEL) &&
    !labels.some((label) => label.key === BUDGET_LABEL);
  const spend = useAgentSpendRead(projectId, isTask);
  const tasks = spend.data?.tasks;
  const paidBy = tasks?.via?.[ticketId] ?? [];
  if (!isTask || !tasks || (tasks.status !== "ready" && paidBy.length === 0)) return null;
  // Until this agent's own costs are calculated there is no total, only what others paid.
  const own = tasks.status === "ready" ? (tasks.by_task[ticketId] ?? 0) : null;
  const total =
    own == null ? null : own + paidBy.reduce((sum, paid) => sum + (paid.micros ?? 0), 0);
  // A share still being priced would make any total wrong, so the lines stand alone until then.
  const pending = paidBy.some((paid) => paid.micros == null);
  // "$0" beside another agent's bill reads as free, so the headline is the whole task.
  const soleOther = own === 0 && paidBy.length === 1 && !pending ? paidBy[0] : null;
  return (
    <div className="flex min-w-0 items-center gap-2 group-data-[columns=2]/ticket:contents">
      <dt className="text-muted-foreground">Cost</dt>
      <dd
        data-testid="factory-ticket-task-cost"
        title="Approximate: what the sessions linked to this task and its tickets spent this month."
      >
        {total != null && !pending && formatUsd(total)}
        {paidBy.length > 0 && (
          <span
            className="block text-muted-foreground"
            data-testid="factory-ticket-task-cost-breakdown"
          >
            {own != null && own > 0 && `${formatUsd(own)} here · `}
            {paidBy.map((paid, index) => (
              <span
                key={paid.agent_id}
                data-testid={`factory-ticket-task-cost-by-${paid.agent_id}`}
                title={`Charged to ${paid.agent_name}'s spend, not this agent's.`}
              >
                {index > 0 && " · "}
                {soleOther ? `by ${paid.agent_name}` : paidByLine(paid)}
              </span>
            ))}
          </span>
        )}
      </dd>
    </div>
  );
}

// A spend-limit question leaves amounts out, since everyone the board is shared with reads it;
// the card adds them from the spend read, which the server allows only the owner and Managers.
export function BudgetAskSpend({
  projectId,
  labels,
}: {
  projectId: string;
  labels: { key: string }[];
}) {
  const isBudget = labels.some((label) => label.key === BUDGET_LABEL);
  const spend = useAgentSpendRead(projectId, isBudget);
  const data = spend.data;
  if (!isBudget || !data?.tracked || data.limit_micros == null) return null;
  return (
    <p data-testid="factory-ticket-budget-spend" className="text-xs text-muted-foreground">
      Spent {formatUsd(data.spent_micros)} of its {formatUsd(data.limit_micros)} monthly limit.
    </p>
  );
}
