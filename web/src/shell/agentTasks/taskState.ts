import type { FactoryStage, Ticket } from "@/lib/factoryApi";
import type { GlobalTask, TaskSubtasks as TaskSubtasksData } from "@/lib/globalTasksApi";

/** What a requester sees a task as: never a board stage, which is the agents' own workflow. */
export type TaskState =
  "Not started" | "In progress" | "Done" | "Canceled" | "Waiting on you" | "Stuck";

/**
 * A task's state, the one mapping from its board stage that the Tasks page, an agent's
 * Tasks panel and the task's detail all use. A task with sub-tasks also reads from them:
 * a question on one that's the viewer's to answer is waiting on them, and a stalled one
 * makes it stuck. *started* is the Tasks list's word on whether anyone has picked it up;
 * `false` reads as Not started, never as work under way. *stuck* is its word that the task
 * is flagged, which outranks both.
 */
export function taskState(
  ticket: Pick<Ticket, "ask" | "completed_at">,
  stage: FactoryStage | undefined,
  viewerId: string | null,
  subtasks?: TaskSubtasksData,
  started?: boolean,
  stuck?: boolean,
): TaskState {
  const state = stageState(ticket, stage, viewerId, subtasks);
  if (state === "In progress" && stuck) return "Stuck";
  return state === "In progress" && started === false ? "Not started" : state;
}

function stageState(
  ticket: Pick<Ticket, "ask" | "completed_at">,
  stage: FactoryStage | undefined,
  viewerId: string | null,
  subtasks?: TaskSubtasksData,
): TaskState {
  if (viewerId !== null && ticket.ask != null && (ticket.ask.responders ?? []).includes(viewerId))
    return "Waiting on you";
  if (stage?.outcome === "cancelled") return "Canceled";
  if (stage?.is_complete || stage?.outcome === "done") return "Done";
  // Before the board's stages load, a recorded finish still reads as Done.
  if (!stage && ticket.completed_at) return "Done";
  if (subtasks?.data.some((subtask) => subtask.needs_you)) return "Waiting on you";
  if (subtasks?.progress?.state === "stuck") return "Stuck";
  return "In progress";
}

/**
 * A listed task's state, the same words its detail uses. The list already answered "is
 * the viewer asked?", so only its stage, whether it has started and whether it's flagged
 * are left to read.
 */
export function listedTaskState(
  task: Pick<GlobalTask, "needs_you" | "stage" | "started" | "stuck">,
): TaskState {
  if (task.needs_you) return "Waiting on you";
  return taskState(
    { ask: null, completed_at: null },
    task.stage,
    null,
    undefined,
    task.started,
    task.stuck,
  );
}
