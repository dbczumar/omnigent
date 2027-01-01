// Goal reads and writes. Every write refreshes goals and the global Tasks list,
// since a goal's task counts and the Tasks filter both change with it.

import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { ApiError } from "@/lib/apiError";
import {
  agentGoalsQueryKey,
  createGlobalGoal,
  deleteGoal,
  globalGoalsQueryKey,
  GOALS_QUERY_KEY,
  listAgentGoals,
  listGlobalGoals,
  updateGoal,
  type GoalCreateInput,
  type GoalStatus,
  type GoalUpdateInput,
} from "@/lib/goalsApi";

const AGENT_GOALS_REFRESH_MS = 10_000;
const TRANSIENT_RETRY_LIMIT = 2;

/**
 * Retries network failures and server errors a few times, but not client errors
 * (a 403 or 404 will not change on retry). Rate limits and timeouts do retry.
 */
export function retryTransientErrors(failureCount: number, error: unknown): boolean {
  if (failureCount >= TRANSIENT_RETRY_LIMIT) return false;
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) {
    return error.status === 408 || error.status === 429;
  }
  return true;
}

export function useAgentGoals(agentId: string | null) {
  return useQuery({
    queryKey: agentGoalsQueryKey(agentId ?? ""),
    queryFn: ({ signal }) => listAgentGoals(agentId as string, signal),
    enabled: agentId !== null && agentId !== "",
    refetchInterval: AGENT_GOALS_REFRESH_MS,
    retry: retryTransientErrors,
  });
}

export function useGlobalGoals(
  params: { status?: GoalStatus | "all"; agentId?: string | null } = {},
) {
  return useQuery({
    queryKey: globalGoalsQueryKey(params),
    queryFn: ({ signal }) => listGlobalGoals(params, signal),
    retry: retryTransientErrors,
  });
}

function invalidateGoalQueries(client: QueryClient) {
  void client.invalidateQueries({ queryKey: GOALS_QUERY_KEY });
  void client.invalidateQueries({ queryKey: ["global-tasks"] });
}

/** Creates a goal. Pass `agent_id` for an agent's goal; omit it for a personal one. */
export function useCreateGoal() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: GoalCreateInput) => createGlobalGoal(input),
    onSuccess: () => invalidateGoalQueries(client),
  });
}

export function useUpdateGoal() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ goalId, patch }: { goalId: string; patch: GoalUpdateInput }) =>
      updateGoal(goalId, patch),
    onSuccess: () => invalidateGoalQueries(client),
  });
}

export function useDeleteGoal() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (goalId: string) => deleteGoal(goalId),
    onSuccess: () => invalidateGoalQueries(client),
  });
}
