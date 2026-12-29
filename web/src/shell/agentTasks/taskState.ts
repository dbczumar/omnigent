import type { FactoryStage, Ticket } from "@/lib/factoryApi";
import type { GlobalTask, TaskMilestones as TaskMilestonesData } from "@/lib/globalTasksApi";

/** What a requester sees a task as: never a board stage, which is the agents' own workflow. */
export type TaskState =
  "Not started" | "In progress" | "Done" | "Canceled" | "Waiting on you" | "Stuck";

/**
 * A task's state. A task with milestones also reads from them: a question on one that's
 * the viewer's to answer is waiting on them, and a stalled one makes it stuck.
 */
export function taskState(
  ticket: Pick<Ticket, "ask" | "completed_at">,
  stage: FactoryStage | undefined,
  viewerId: string | null,
  milestones?: TaskMilestonesData,
): TaskState {
  if (viewerId !== null && ticket.ask != null && (ticket.ask.responders ?? []).includes(viewerId))
    return "Waiting on you";
  if (stage?.outcome === "cancelled") return "Canceled";
  if (stage?.is_complete || stage?.outcome === "done") return "Done";
  // Before the board's stages load, a recorded finish still reads as Done.
  if (!stage && ticket.completed_at) return "Done";
  if (milestones?.data.some((milestone) => milestone.needs_you)) return "Waiting on you";
  if (milestones?.progress?.state === "stuck") return "Stuck";
  return "In progress";
}

/**
 * A listed task's state, the same words its detail uses. The list already answered "is
 * the viewer asked?", so only its stage and whether it has started are left to read;
 * Stuck shows as a flag beside it.
 */
export function listedTaskState(
  task: Pick<GlobalTask, "needs_you" | "stage" | "started">,
): TaskState {
  if (task.needs_you) return "Waiting on you";
  const state = taskState({ ask: null, completed_at: null }, task.stage, null);
  // Nobody has picked it up yet, so it mustn't read as work under way.
  return state === "In progress" && task.started === false ? "Not started" : state;
}
