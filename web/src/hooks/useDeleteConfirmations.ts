import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { GOALS_QUERY_KEY } from "@/lib/goalsApi";
import { NEEDS_YOU_QUERY_KEY } from "@/lib/needsYouApi";
import {
  DELETE_CONFIRMATIONS_QUERY_KEY,
  decideDeleteConfirmation,
  deleteConfirmationQueryKey,
  listDeleteConfirmations,
  type DeleteConfirmation,
  type DeleteConfirmationDecision,
} from "@/lib/deleteConfirmationsApi";

/** The caller's deletions still waiting on them, for Needs you. */
export function usePendingDeleteConfirmations() {
  return useQuery({
    queryKey: DELETE_CONFIRMATIONS_QUERY_KEY,
    queryFn: listDeleteConfirmations,
    refetchInterval: 5_000,
  });
}

/** Approve or keep one deletion, then refresh every view that shows it. */
export function useDecideDeleteConfirmation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, decision }: { id: string; decision: DeleteConfirmationDecision }) =>
      decideDeleteConfirmation(id, decision),
    onSuccess: (settled: DeleteConfirmation) => {
      queryClient.setQueryData(deleteConfirmationQueryKey(settled.id), settled);
      queryClient.setQueryData<DeleteConfirmation[]>(DELETE_CONFIRMATIONS_QUERY_KEY, (prev) =>
        prev?.filter((item) => item.id !== settled.id),
      );
      void queryClient.invalidateQueries({ queryKey: DELETE_CONFIRMATIONS_QUERY_KEY });
      void queryClient.invalidateQueries({ queryKey: NEEDS_YOU_QUERY_KEY });
      if (settled.target === "goal") {
        void queryClient.invalidateQueries({ queryKey: GOALS_QUERY_KEY });
      } else if (settled.agent_id) {
        // The held skill save's chat card reads the same answer.
        void queryClient.invalidateQueries({
          queryKey: ["omni-agents", settled.agent_id, "skill-saves", settled.target_id],
        });
      }
    },
  });
}
