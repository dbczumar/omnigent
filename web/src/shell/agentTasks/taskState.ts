import type { FactoryStage, Ticket } from "@/lib/factoryApi";

/** What a requester sees a task as: never a board stage, which is the agents' own workflow. */
export type TaskState = "In progress" | "Done" | "Canceled" | "Waiting on you";

export function taskState(
  ticket: Pick<Ticket, "ask" | "completed_at">,
  stage: Pick<FactoryStage, "is_complete" | "outcome"> | undefined,
  viewerId: string | null,
): TaskState {
  if (viewerId !== null && ticket.ask != null && (ticket.ask.responders ?? []).includes(viewerId))
    return "Waiting on you";
  if (stage?.outcome === "cancelled") return "Canceled";
  if (stage?.is_complete || stage?.outcome === "done") return "Done";
  // Before the board's stages load, a recorded finish still reads as Done.
  if (!stage && ticket.completed_at) return "Done";
  return "In progress";
}
