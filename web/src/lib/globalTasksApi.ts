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
import type { TicketPriority } from "@/lib/ticketPriority";
import { TARGET_DATE_LABEL } from "@/projectHome/factoryTicketLabels";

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
  /** Who is doing it: the agent whose board it's on, else the assignee's role name or email. */
  agent: string | null;
  /** The agent's id when the task is on an agent's own board, so it has no project. */
  agent_id?: string | null;
  /** `"omni"` when that agent is the built-in Omni. */
  agent_builtin?: string | null;
  target_date: string | null;
  /** Omitted by older servers, which read as no priority. */
  priority?: TicketPriority;
  created_at: number;
  updated_at: number;
  ask: TicketAsk | null;
  needs_you: boolean;
  /** The ticket's `needs-human` label value, while its ask is open. */
  needs_human: string | null;
  mine: boolean;
  stuck: boolean;
  /** On a creator's board, the name of the agent it made that is doing this task. */
  via?: string | null;
}

export interface GlobalTaskProject {
  id: string;
  name: string;
  can_file: boolean;
}

/** One of `projects` that is an agent's board, so a task can be handed to that agent. */
export interface GlobalTaskAgent extends GlobalTaskProject {
  description: string;
  builtin: string | null;
}

export interface GlobalTaskList {
  data: GlobalTask[];
  projects: GlobalTaskProject[];
  agents?: GlobalTaskAgent[];
  truncated: boolean;
}

export type TaskShow = "mine" | "all";

export const globalTaskKeys = {
  all: ["global-tasks"] as const,
  list: (show: TaskShow, doneDays: number) => ["global-tasks", show, doneDays] as const,
};

export { TARGET_DATE_LABEL };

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
  priority?: TicketPriority;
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
    ...(task.priority && task.priority !== "none" ? { priority: task.priority } : {}),
  });
}

/** Reply to a task's open question; the comment answers it. */
export function replyToTask(task: GlobalTask, text: string): Promise<unknown> {
  return commentOnTicket(task.project_id, task.id, text);
}

/**
 * Approve a task's open sign-off ask by recording the sign-off itself. A comment would
 * answer the ask without giving the sign-off, so one the caller can't give here fails.
 */
export async function approveTask(task: GlobalTask): Promise<unknown> {
  const reason = task.ask?.reason;
  if (!reason || reason === "question") throw new Error("Nothing here to approve.");
  const signOffs = await getTicketSignOffs(task.project_id, task.id);
  const pending = signOffs.pending.find(
    (item) =>
      item.id === reason && item.eligible && item.action === "approve" && item.scope === "ticket",
  );
  if (!pending) throw new Error("Open the task to give this sign-off.");
  return approveTicketSignOff(task.project_id, task.id, {
    id: pending.id,
    snapshot: signOffs.snapshot,
  });
}

/**
 * Hold a task's open ask: comment while restating its `needs-human` label, so the write
 * doesn't count as the answer and the ask stays open with you.
 */
export async function holdTask(task: GlobalTask): Promise<unknown> {
  const res = await authenticatedFetch(
    `/v1/projects/${encodeURIComponent(task.project_id)}/tickets/${encodeURIComponent(task.id)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        add_labels: [{ key: "needs-human", value: task.needs_human ?? "" }],
        comment: "On hold: not approved yet.",
      }),
    },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return res.json();
}

export const agentTaskKeys = {
  board: (projectId: string) => ["global-tasks", "board", projectId] as const,
};

/** One agent's tasks: every ticket on its admin board, with the asks routed to the caller. */
export async function listAgentTasks(
  projectId: string,
  signal?: AbortSignal,
): Promise<GlobalTask[]> {
  const params = new URLSearchParams({ show: "all", done_days: "7", project: projectId });
  const res = await authenticatedFetch(`/v1/factory/tasks?${params}`, { signal });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return ((await res.json()) as GlobalTaskList).data;
}
