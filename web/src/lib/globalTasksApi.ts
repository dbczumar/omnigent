import { apiErrorFromResponse } from "@/lib/apiError";
import {
  approveTicketSignOff,
  commentOnTicket,
  createTicket,
  getTicketSignOffs,
  type Ticket,
  type TicketAsk,
  type TicketLabel,
} from "@/lib/factoryApi";
import { authenticatedFetch } from "@/lib/identity";

/** A task is a Factory ticket, with the board it's on and its state read from that board. */
export interface GlobalTask {
  id: string;
  number: number | null;
  project_id: string;
  project_name: string;
  title: string;
  latest_update: string;
  stage: { id: string; name: string; is_complete: boolean; outcome: "done" | "cancelled" | null };
  state: "in_progress" | "done";
  canceled: boolean;
  requested_by: string | null;
  owner_id: string | null;
  agent: string | null;
  target_date: string | null;
  created_at: number;
  updated_at: number;
  ask: TicketAsk | null;
  needs_you: boolean;
  mine: boolean;
  stuck: boolean;
}

export interface GlobalTaskProject {
  id: string;
  name: string;
  can_file: boolean;
}

export interface GlobalTaskList {
  data: GlobalTask[];
  projects: GlobalTaskProject[];
  truncated: boolean;
}

export type TaskShow = "mine" | "all";

export const globalTaskKeys = {
  all: ["global-tasks"] as const,
  list: (show: TaskShow, doneDays: number) => ["global-tasks", show, doneDays] as const,
};

export const TARGET_DATE_LABEL = "target-date";

/** Every task the caller can see, read in one request across all their boards. */
export async function listGlobalTasks(
  show: TaskShow,
  doneDays: number,
  signal?: AbortSignal,
): Promise<GlobalTaskList> {
  const params = new URLSearchParams({ show, done_days: String(doneDays) });
  const res = await authenticatedFetch(`/v1/factory/tasks?${params}`, { signal });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as GlobalTaskList;
}

export interface NewTask {
  projectId: string;
  title: string;
  description: string;
  targetDate: string | null;
}

/** File a task on a project's board, where the project's lead takes it. */
export function createGlobalTask(task: NewTask): Promise<Ticket> {
  const labels: TicketLabel[] = task.targetDate
    ? [{ key: TARGET_DATE_LABEL, value: task.targetDate }]
    : [];
  return createTicket(task.projectId, {
    title: task.title,
    description: task.description,
    labels,
  });
}

/** Reply to a task's open question; the comment answers it. */
export function replyToTask(task: GlobalTask, text: string): Promise<unknown> {
  return commentOnTicket(task.project_id, task.id, text);
}

/**
 * Approve a task's open ask. A pending ticket sign-off the caller may give is recorded as
 * the sign-off itself; any other ask is answered with an approving comment.
 */
export async function approveTask(task: GlobalTask): Promise<unknown> {
  if (task.ask && task.ask.reason !== "question") {
    const signOffs = await getTicketSignOffs(task.project_id, task.id);
    const pending = signOffs.pending.find(
      (item) =>
        item.id === task.ask?.reason &&
        item.eligible &&
        item.action === "approve" &&
        item.scope === "ticket",
    );
    if (pending) {
      return approveTicketSignOff(task.project_id, task.id, {
        id: pending.id,
        snapshot: signOffs.snapshot,
      });
    }
  }
  return commentOnTicket(task.project_id, task.id, "Approved.");
}

/** Hold a task's open ask: answer it without approving, so the work waits. */
export function holdTask(task: GlobalTask): Promise<unknown> {
  return commentOnTicket(task.project_id, task.id, "Hold: not approved yet.");
}
