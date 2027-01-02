// The state moves a task's viewer can make, shared by the Tasks row's menu, the task detail's
// State picker and its header. Every state change goes through one write here.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { RotateCcwIcon } from "lucide-react";
import type { FactoryStage } from "@/lib/factoryApi";
import { commentOnTicket, factoryKeys, updateTicket } from "@/lib/factoryApi";
import { activeStages, endStages, stageOutcome } from "@/lib/factoryStages";
import { globalTaskKeys, transitionGlobalTask } from "@/lib/globalTasksApi";
import { TaskStateIcon } from "@/pages/globalTasks/TaskStateIcon";

export type TicketStateMoveKind = "done" | "cancel" | "reopen";

export interface TicketStateMove {
  kind: TicketStateMoveKind;
  stageId: string;
}

/**
 * The moves the viewer can make on a task, in the order the menus list them. Anyone who can edit
 * the board may finish or reopen; only the requester may cancel an open task. A finished task's
 * only move is to reopen it, to the first active stage, where tasks start.
 */
export function ticketStateMoves(
  ticket: { stageId: string; requestedBy: string | null },
  stages: readonly FactoryStage[],
  viewerId: string | null,
  canEdit: boolean,
): TicketStateMove[] {
  if (!canEdit) return [];
  const outcome = stageOutcome(
    stages,
    stages.find((stage) => stage.id === ticket.stageId),
  );
  if (outcome !== null) {
    const reopenStage = activeStages(stages)[0];
    return reopenStage ? [{ kind: "reopen", stageId: reopenStage.id }] : [];
  }
  const moves: TicketStateMove[] = [];
  const doneStage = endStages(stages).find((stage) => stageOutcome(stages, stage) === "done");
  if (doneStage) moves.push({ kind: "done", stageId: doneStage.id });
  const cancelStage = endStages(stages).find(
    (stage) => stageOutcome(stages, stage) === "cancelled",
  );
  const isRequester = viewerId !== null && ticket.requestedBy === viewerId;
  if (cancelStage && isRequester) moves.push({ kind: "cancel", stageId: cancelStage.id });
  return moves;
}

/** A move's icon and name: the state icon it leads to, then the name the menu or picker uses. */
export function TaskStateMoveLabel({ kind, name }: { kind: TicketStateMoveKind; name: string }) {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span aria-hidden="true" className="flex shrink-0">
        {kind === "reopen" ? (
          <RotateCcwIcon className="size-[15px]" />
        ) : (
          <TaskStateIcon state={kind === "done" ? "done" : "canceled"} />
        )}
      </span>
      <span className="truncate">{name}</span>
    </span>
  );
}

export function ticketStateMutationKey(projectId: string, ticketId: string) {
  return [...factoryKeys.ticket(projectId, ticketId), "state"] as const;
}

/** The one write behind every state move. A cancel's comment is the caller's to word. */
export function useTicketStateMove(
  projectId: string,
  ticketId: string,
  options?: { isLifecycleTask?: boolean },
) {
  const isLifecycleTask = Boolean(options?.isLifecycleTask);
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey: ticketStateMutationKey(projectId, ticketId),
    // The comment is its own write on Factory board tickets; lifecycle tasks carry it in PATCH.
    mutationFn: async ({
      stageId,
      comment,
      moveKind,
    }: {
      stageId: string;
      comment?: string;
      moveKind?: TicketStateMoveKind;
    }) => {
      if (isLifecycleTask) {
        const targetState =
          moveKind === "cancel" || stageId === "canceled" || stageId === "cancelled"
            ? "canceled"
            : "done";
        await transitionGlobalTask(ticketId, {
          state: targetState,
          change_summary: comment ?? (targetState === "done" ? "Marked done" : "Canceled"),
        });
        return;
      }
      await updateTicket(projectId, ticketId, { stage_id: stageId });
      if (comment !== undefined) await commentOnTicket(projectId, ticketId, comment);
    },
    // Resolves after the refetch, so the row's stage and detail view are fresh immediately.
    onSuccess: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: factoryKeys.ticket(projectId, ticketId) }),
        queryClient.invalidateQueries({ queryKey: factoryKeys.board(projectId) }),
        queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
        queryClient.invalidateQueries({ queryKey: globalTaskKeys.detail(ticketId) }),
        queryClient.invalidateQueries({ queryKey: ["needs-you"] }),
      ]),
  });
}
