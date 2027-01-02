import type { QueryClient } from "@tanstack/react-query";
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
import { fileOmniAgentTask } from "@/lib/omniAgentsApi";
import { priorityLevel, type TicketPriority } from "@/lib/ticketPriority";
import { TARGET_DATE_LABEL } from "@/pages/globalTasks/taskLabels";
import { humanizeToolName, splitToolName } from "@/lib/toolTitle";

/** A task is a Factory ticket, with the board it's on and its state read from that board. */
/**
 * A task's typed lifecycle, as newer servers report it. Older servers omit it, and their
 * `state` and `needs_you` say the same thing.
 */
export type TaskLifecycleState =
  | "queued"
  | "running"
  | "waiting_on_user"
  | "waiting_on_dependency"
  | "paused_budget"
  | "stuck"
  | "done"
  | "canceled";

export type TaskPauseReason = "budget";

export interface GlobalTask {
  id: string;
  number: number | null;
  project_id: string;
  project_name: string;
  title: string;
  latest_update: string;
  stage: { id: string; name: string; is_complete: boolean; outcome: "done" | "cancelled" | null };
  /** Older servers send only in_progress and done, and tell Needs you by `needs_you`. */
  state: "needs_you" | "in_progress" | "done";
  /** The typed lifecycle; omitted by older servers, which `state` and `needs_you` describe. */
  lifecycle_state?: TaskLifecycleState;
  /** The goal this task advances, when the server links one; omitted by older servers. */
  goal_id?: string | null;
  goal?: { id: string; title: string; status?: string } | null;
  /** False while it waits in its board's first stage with no update; older servers omit it. */
  started?: boolean;
  canceled: boolean;
  requested_by: string | null;
  owner_id: string | null;
  /** Who is doing it: the agent whose board it's on, else the assignee's role name or email. */
  agent: string | null;
  /** The agent's id when the task is on an agent's own board, so it has no project. */
  agent_id?: string | null;
  /** `"omni"` when that agent is the built-in Omni. */
  agent_builtin?: string | null;
  /** That agent's pixel-avatar name; omitted by older servers. */
  agent_icon?: string | null;
  target_date: string | null;
  /** Omitted by older servers, which read as no priority. */
  priority?: TicketPriority;
  /** The ticket's labels as its view shows them; omitted by older servers. */
  labels?: TicketLabel[];
  created_at: number;
  updated_at: number;
  ask: TicketAsk | null;
  needs_you: boolean;
  /**
   * Whether the viewer answers the task's own ask or prompt; `needs_you` also counts its
   * sub-tasks' questions. Omitted by older servers.
   */
  ask_needs_you?: boolean;
  /** The ticket's `needs-human` label value, while its ask is open. */
  needs_human: string | null;
  mine: boolean;
  /** When the task last moved, in epoch seconds; older servers send only `updated_at`. */
  last_moved_at?: number | null;
  /** The kind of work, as the agents label it; null until they do. */
  category?: string | null;
  /** Where the task came from; null for one filed before sources were recorded. */
  source?: GlobalTaskSource | null;
  /** Older servers' flag for a stalled task; a stall is now a recovery ask under Needs you. */
  stuck?: boolean;
  /** Why an older server flagged it, e.g. a hand-off that never reached its agent. */
  stuck_reason?: string | null;
  /** True while the task is paused (see `pause_reason` for why). */
  paused?: boolean;
  /** Why the task is paused, e.g. `"budget"` while its agent is at its monthly spend limit. */
  pause_reason?: TaskPauseReason | null;
  /** For a task a chat handed to another agent, who has it and whether they've started. */
  hand_off?: TaskHandOff | null;
  /** On a creator's board, the name of the agent it made that is doing this task. */
  via?: string | null;
  /** The project this task is realized through, when the viewer can open it. */
  task_project?: { id: string; name: string } | null;
  /** Its sub-tasks' count and the state they give it; null for a task without any. */
  progress?: TaskProgress | null;
  /**
   * Its sub-tasks as rows, in the task's order: only those the viewer can read, so
   * `progress` may count more. Older servers omit it.
   */
  sub_tasks?: GlobalTask[];
  /** The sub-task whose question is waiting on the viewer, when one is. */
  waiting_on?: WaitingSubtask | null;
  /** Every sub-task whose question is waiting on the viewer, in the task's order; older
   * servers send only `waiting_on`. */
  waiting_on_all?: WaitingSubtask[];
  /** A permission prompt a session working it is stopped on; older servers omit it. */
  approval?: TaskApproval | null;
  /**
   * Whether a session linked to it that the viewer can read is running now: a turn, or
   * background work after one, on a live runner. Always false once it's done. A task
   * whose sub-task runs isn't itself running; read its `sub_tasks`. Older servers omit it.
   */
  running?: boolean;
  /**
   * Whether the task is in hand: in progress and assigned to an agent, neither waiting on a
   * person nor stuck, with or without a live worker. A task spins while any of its sub-tasks
   * does. Always false once it's done. Older servers omit it.
   */
  spinning?: boolean;
  /** What a running session says it's doing, from its own task list; null when it says nothing. */
  step?: string | null;
  /**
   * The newest sessions linked to it that the viewer can read (at most three), watched on
   * the updates stream so the list hears them start, stop or move on. Empty once it's done.
   */
  worker_session_ids?: string[];
  /** The originating chat session where this task was created, when applicable. */
  requester_session_id?: string | null;
}

/** The kinds of place a task can come from. */
export type TaskSourceKind =
  | "slack"
  | "gmail"
  | "github"
  | "pagerduty"
  | "jira"
  | "linear"
  | "google_calendar"
  | "chat"
  | "agent"
  | "person"
  | "schedule";

/** Where a task came from, as it was recorded when the task was filed. */
export interface GlobalTaskSource {
  kind: string;
  /** e.g. "Slack", or the asking agent's name. */
  name: string;
  /** e.g. the channel or repo an automation watches. */
  where: string | null;
  who: string | null;
  /** Epoch seconds. */
  when: number | null;
  url: string | null;
  /** The item's opening words. */
  quote: string | null;
  /** The automation that filed it, when one did. */
  automation: { id: string; name: string | null } | null;
}

/** The session stopped on a permission prompt for a task, and what the prompt asks. */
export interface TaskApproval {
  session_id: string;
  /** e.g. "approve git checkout". */
  action: string;
  /** The tool, when `action` only names it; older servers omit it. */
  tool_name?: string | null;
  /** The prompt this names; older servers omit it, and the row then only opens the session. */
  elicitation_id?: string;
  /** The board and ticket the prompt is on: a sub-task's shows on its task's row. */
  project_id?: string;
  ticket_id?: string;
  /**
   * Answered through the agent's API: the person asked for the task or manages the agent,
   * but can't open the worker's session, which runs as the agent.
   */
  through_agent?: boolean;
  /** Whether Approve or Reject answers it, with nothing to fill in. */
  yes_no?: boolean;
  /** A native harness's delivery attempt, sent back with the answer as the card sends it. */
  native_delivery_attempt?: string | null;
  /** The answer a resend must repeat, after a delivery the worker may not have seen. */
  native_delivery_action?: "accept" | "decline" | null;
  /** What "Don't ask again" would keep allowing on the person's later workers, if offered. */
  remember?: string | null;
  /** Sent back with "Don't ask again", so the rule saved is the request shown. */
  remember_fingerprint?: string | null;
}

/** Approve or reject a task's prompt through its agent, for someone who can't open the worker. */
export async function answerTaskPrompt(
  approval: TaskApproval,
  action: "accept" | "decline",
  { remember = false }: { remember?: boolean } = {},
): Promise<unknown> {
  if (!approval.project_id || !approval.ticket_id || !approval.elicitation_id)
    throw new Error("Open the task to answer this prompt.");
  const res = await authenticatedFetch(
    `/v1/omni-agents/${encodeURIComponent(approval.project_id)}/tasks/${encodeURIComponent(
      approval.ticket_id,
    )}/prompt`,
    {
      method: "POST",
      retryRateLimited: true,
      replaces: `task-prompt:${approval.elicitation_id}:answer`,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        elicitation_id: approval.elicitation_id,
        action,
        native_delivery_attempt: approval.native_delivery_attempt ?? null,
        ...(remember
          ? { remember: true, request_fingerprint: approval.remember_fingerprint ?? null }
          : {}),
      }),
    },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return res.json();
}

/** "Waiting on you · approve git checkout" for a task only a permission prompt holds up. */
export function approvalWait(task: Pick<GlobalTask, "ask" | "approval">): string | null {
  if (task.ask != null || !task.approval) return null;
  const { action, tool_name: toolName } = task.approval;
  if (!toolName) return `Waiting on you · ${action}`;
  // Worded as the chat titles the call, e.g. "approve update ticket", never the tool id.
  const { server, tool } = splitToolName(toolName);
  const label = humanizeToolName(tool, server);
  return `Waiting on you · approve ${label.charAt(0).toLowerCase()}${label.slice(1)}`;
}

/** Where a handed-off task stands; `started` is null when the server can't tell. */
export interface TaskHandOff {
  agent: string;
  session_id: string | null;
  started: boolean | null;
  /** The receiving agent answered the handing chat; omitted by older servers. */
  acknowledged?: boolean;
  /** Its own task number, e.g. "T-3", when its acknowledgement names one. */
  their_task?: string | null;
  /** That agent's pixel-avatar name; omitted by older servers. */
  agent_icon?: string | null;
  /** `"omni"` when that agent is the built-in Omni. */
  agent_builtin?: string | null;
  /** That agent's id; omitted by older servers, and null when it can't be read. */
  agent_id?: string | null;
  since: number;
  stalled: boolean;
}

/**
 * Where an open handed-off task stands, in plain words, else null. The receiver's own task
 * number isn't named: it's on a board the person can't open.
 */
export function handOffStatus(task: GlobalTask): string | null {
  const handOff = task.hand_off;
  if (!handOff || task.state === "done") return null;
  if (handOff.their_task || handOff.started === true) {
    return `Handed to ${handOff.agent}, working on it`;
  }
  if (handOff.started === false) return `Handed to ${handOff.agent}, not started yet`;
  return `Handed to ${handOff.agent}`;
}

/**
 * Whether nobody has picked an open task up yet: it waits in its board's first stage, or it was
 * handed off and its worker hasn't started. Such a task is to-do work, not in progress.
 */
export function isNotStarted(
  task: Pick<GlobalTask, "started" | "hand_off" | "lifecycle_state"> & {
    state?: GlobalTask["state"];
    stage?: GlobalTask["stage"];
  },
): boolean {
  if (
    task.state === "done" ||
    task.lifecycle_state === "done" ||
    task.lifecycle_state === "canceled"
  )
    return false;
  // A task in the queued lifecycle state (or queued stage) is always To do, never In progress.
  if (
    task.lifecycle_state === "queued" ||
    (task.state as string | undefined) === "queued" ||
    task.stage?.id === "queued"
  )
    return true;
  const handOff = task.hand_off;
  if (handOff && !handOff.their_task && handOff.started !== null) return !handOff.started;
  if (task.started === false) return true;
  return false;
}

/**
 * Whether a latest update is board bookkeeping rather than news about the work.
 * v2 servers filter bookkeeping updates before serialization, so the client only
 * suppresses blank updates rather than regex-parsing English prose.
 */
export function isBoardBookkeeping(update: string, _stageName?: string | null): boolean {
  return update.trim().length === 0;
}

/** A task's state, read from its sub-tasks' stages and asks; never stored. */
export type TaskProgressState = "in_progress" | "waiting" | "stuck" | "done";

export interface TaskProgress {
  done: number;
  total: number;
  state: TaskProgressState;
}

export interface WaitingSubtask {
  project_id: string;
  ticket_id: string;
  number: number | null;
  title: string;
  ask: TicketAsk | null;
  needs_human: string | null;
}

export type SubtaskStatus =
  "not_started" | "in_progress" | "waiting" | "stuck" | "done" | "dropped";

/** One of a task's ordered child tickets. A null status is a ticket that's gone. */
export interface Subtask {
  project_id: string;
  ticket_id: string;
  number: number | null;
  title: string | null;
  status: SubtaskStatus | null;
  target_date: string | null;
  question: string | null;
  needs_you: boolean;
  dropped_by: string | null;
  /** On another agent's board the viewer can't read: only its status shows. */
  hidden: boolean;
  /** On the agent's own boards, so a person can change it from the task. */
  editable: boolean;
  updated_at: number | null;
}

/** The ticket on another agent's board that asks the viewer down a task's hand-off. */
export interface HandOffAsk {
  project_id: string;
  ticket_id: string;
  number: number | null;
  title: string;
  project_name: string;
}

export interface TaskSubtasks {
  task_id: string;
  progress: TaskProgress | null;
  data: Subtask[];
  /** Omitted by older servers. */
  hand_off_ask?: HandOffAsk | null;
}

/**
 * Each open question on a task, as the ticket that asks it: the task's own first, then
 * its sub-tasks' in the task's order. Keyed by that ticket, each keeps its place while
 * the others come and go.
 */
export function taskAsks(task: GlobalTask): GlobalTask[] {
  const subtasks = task.waiting_on_all ?? (task.waiting_on ? [task.waiting_on] : []);
  // The server sends the task's own ask whoever answers it; older servers don't say whose.
  const own =
    subtasks.length === 0 || (task.ask_needs_you ?? (task.ask != null || task.approval != null));
  return [
    ...(own ? [task] : []),
    // Answering writes to the sub-task. The task's own prompt stays on the task's entry.
    ...subtasks.map((subtask) => ({
      ...task,
      project_id: subtask.project_id,
      id: subtask.ticket_id,
      ask: subtask.ask,
      needs_human: subtask.needs_human,
      approval: null,
    })),
  ];
}

/** The key of the ticket a question is asked on. */
export function askKey(asked: Pick<GlobalTask, "project_id" | "id">): string {
  return `${asked.project_id}:${asked.id}`;
}

/** Why a task waits for its agent's monthly limit to free up, in its row's hover. */
export const PAUSED_BUDGET_REASON = "Paused: its agent reached its monthly spend limit";

export interface GlobalTaskProject {
  id: string;
  name: string;
  can_file: boolean;
}

/** One of `projects` that is an agent's board, so a task can be handed to that agent. */
export interface GlobalTaskAgent extends GlobalTaskProject {
  description: string;
  builtin: string | null;
  /** Its pixel-avatar name; omitted by older servers. */
  icon?: string | null;
}

export interface GlobalTaskList {
  data: GlobalTask[];
  projects: GlobalTaskProject[];
  agents?: GlobalTaskAgent[];
  truncated: boolean;
  /** One question per cause of stalled tasks; older servers omit it. */
  recovery_asks?: RecoveryAsk[];
}

/** One of a recovery ask's answers, run by the server for every task it covers. */
export interface RecoveryOption {
  id: string;
  label: string;
}

/** A task a recovery ask covers; older entries are the bare ticket id. */
export type RecoveryTaskRef = string | { project_id: string; ticket_id: string };

/** Why tasks stalled, as the server groups them: one ask per kind and agent, host or model. */
export interface RecoveryCause {
  kind: string;
  agent?: string | null;
  agent_id?: string | null;
  host?: string | null;
}

/** What a stall asks the requester: one short question, a few answers, and the tasks it covers. */
export interface RecoveryAsk {
  id: string;
  question: string;
  options: RecoveryOption[];
  ticket_ids: RecoveryTaskRef[];
  raised_at: number;
  cause: RecoveryCause;
}

/** Answer a recovery ask; one already answered counts as done, since the first answer runs. */
export async function answerRecoveryAsk(
  id: string,
  option: string,
): Promise<{ alreadyAnswered: boolean }> {
  const res = await authenticatedFetch(
    `/v1/omni-agents/recovery-asks/${encodeURIComponent(id)}/answer`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ option }),
      retryRateLimited: true,
    },
  );
  if (res.status === 409) return { alreadyAnswered: true };
  if (!res.ok) throw await apiErrorFromResponse(res);
  return { alreadyAnswered: false };
}

export type TaskShow = "mine" | "all";

/**
 * Whose tasks an agent's panel lists; "all" is everything the viewer can see there, which is
 * everyone's requests only for the agent's owner and Managers.
 */
export type AgentTaskFilter = "mine" | "projects" | "all";

/**
 * Which tasks a list reads. With no `project` it's every board the caller can see, under
 * `show`; with one it's that board (an agent's or a project's) under `filter`, plus the
 * asks there routed to the caller.
 */
export interface TaskListScope {
  show?: TaskShow;
  doneDays: number;
  project?: string;
  filter?: AgentTaskFilter;
  /** Only the tasks advancing this goal, when set. */
  goalId?: string | null;
}

export const globalTaskKeys = {
  all: ["global-tasks"] as const,
  detail: (taskId: string) => ["global-tasks", "detail", taskId] as const,
  list: (show: TaskShow, doneDays: number) => ["global-tasks", show, doneDays] as const,
  scope: (scope: TaskListScope) => {
    const base =
      scope.project == null
        ? globalTaskKeys.list(scope.show ?? "mine", scope.doneDays)
        : scope.filter == null && scope.show != null
          ? (["global-tasks", "project", scope.project, scope.show, scope.doneDays] as const)
          : ([
              "global-tasks",
              "board",
              scope.project,
              scope.filter ?? "mine",
              scope.doneDays,
            ] as const);
    // A goal's list is its own cache entry, apart from the unfiltered one.
    return scope.goalId ? ([...base, "goal", scope.goalId] as const) : base;
  },
};

export { TARGET_DATE_LABEL };

/**
 * How far back every task list reads done tasks: the most the server serves. Done folds
 * away under its own heading, so it isn't cut to a recent window.
 */
export const TASKS_DONE_DAYS = 365;

/** An agent's Tasks tab: its board under *filter*, with its done tasks. */
export function agentBoardScope(
  projectId: string,
  filter: AgentTaskFilter = "mine",
): TaskListScope {
  return { project: projectId, filter, doneDays: TASKS_DONE_DAYS };
}

/**
 * Seeds a brand-new agent's Mine board as empty. Nothing has run on it yet, so its Tasks panel
 * shows its empty state at once instead of loading; a board already cached is left alone.
 */
export function seedNewAgentTasks(queryClient: QueryClient, projectId: string): void {
  const key = globalTaskKeys.scope(agentBoardScope(projectId, "mine"));
  if (queryClient.getQueryData(key) !== undefined) return;
  queryClient.setQueryData<GlobalTaskList>(key, { data: [], projects: [], truncated: false });
}

/**
 * A project page's List: every ticket on its board, with the agent task the project
 * realizes, if any.
 */
export function projectTasksScope(projectId: string): TaskListScope {
  return { project: projectId, show: "all", doneDays: TASKS_DONE_DAYS };
}

/** The tasks in *scope*, read in one request across every board it covers. */
export async function listTasks(
  scope: TaskListScope,
  signal?: AbortSignal,
): Promise<GlobalTaskList> {
  const doneDays = String(scope.doneDays);
  const filters: Record<string, string> =
    scope.project == null
      ? { show: scope.show ?? "mine", done_days: doneDays }
      : scope.filter == null && scope.show != null
        ? { show: scope.show, done_days: doneDays, project: scope.project, agent_id: scope.project }
        : {
            done_days: doneDays,
            project: scope.project,
            agent_id: scope.project,
            filter: scope.filter ?? "mine",
          };
  const params = new URLSearchParams(
    scope.goalId ? { ...filters, goal_id: scope.goalId } : filters,
  );
  const res = await authenticatedFetch(`/v1/factory/tasks?${params}`, { signal });
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as Partial<GlobalTaskList> & { tasks?: GlobalTask[] };
  return {
    data: Array.isArray(body.data) ? body.data : Array.isArray(body.tasks) ? body.tasks : [],
    projects: Array.isArray(body.projects) ? body.projects : [],
    agents: Array.isArray(body.agents) ? body.agents : undefined,
    truncated: Boolean(body.truncated),
    recovery_asks: Array.isArray(body.recovery_asks) ? body.recovery_asks : [],
  };
}

export interface GlobalTaskNeedsYouItem {
  id: string;
  item_kind: string;
  status: string;
  title: string;
  body: string;
  created_at: number;
  updated_at: number;
}

export interface GlobalTaskDetail {
  task: GlobalTask & {
    description?: string | null;
    change_summary?: string | null;
    result_summary?: string | null;
    ticket_id?: string | null;
  };
  needs_you: GlobalTaskNeedsYouItem[];
}

/** Read one agent task with its current lifecycle status, updates, and open Needs-you items. */
export async function getGlobalTask(
  taskId: string,
  signal?: AbortSignal,
): Promise<GlobalTaskDetail> {
  const res = await authenticatedFetch(`/v1/factory/tasks/${encodeURIComponent(taskId)}`, {
    signal,
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  const body = (await res.json()) as Partial<GlobalTaskDetail>;
  if (!body.task) throw new Error("Task detail response missing task payload");
  return {
    task: body.task,
    needs_you: Array.isArray(body.needs_you) ? body.needs_you : [],
  };
}

export interface TransitionGlobalTaskBody {
  state: TaskLifecycleState;
  change_summary?: string;
  result_summary?: string;
}

/** Transition an agent lifecycle task via ``PATCH /v1/factory/tasks/{task_id}``. */
export async function transitionGlobalTask(
  taskId: string,
  body: TransitionGlobalTaskBody,
): Promise<GlobalTask> {
  const res = await authenticatedFetch(`/v1/factory/tasks/${encodeURIComponent(taskId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    retryRateLimited: true,
    replaces: `factory-task:${taskId}:state`,
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  const payload = (await res.json()) as { task?: GlobalTask };
  if (!payload.task) throw new Error("Task transition response missing task payload");
  return payload.task;
}

/** Retry or re-dispatch a stuck agent task via ``POST /v1/factory/tasks/{task_id}/dispatch-plain``. */
export async function retryGlobalTask(taskId: string): Promise<GlobalTask> {
  const res = await authenticatedFetch(
    `/v1/factory/tasks/${encodeURIComponent(taskId)}/dispatch-plain`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
      retryRateLimited: true,
    },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  const payload = (await res.json()) as { task?: GlobalTask };
  if (!payload.task) throw new Error("Task retry response missing task payload");
  return payload.task;
}

export interface NewTask {
  projectId: string;
  /** The agent whose board the task goes on, when the board is an agent's. */
  agentId?: string;
  title: string;
  description: string;
  targetDate: string | null;
  priority?: TicketPriority;
}

/**
 * File a task on a board. An agent's task goes through the agent, so it's recorded and
 * started as the agent's own tasks are; a project's task goes on the project's board, where
 * the project's lead takes it.
 */
export function createGlobalTask(task: NewTask): Promise<Ticket> {
  if (task.agentId) {
    return fileOmniAgentTask(task.agentId, {
      title: task.title,
      description: task.description,
      targetDate: task.targetDate,
      priority: task.priority,
    });
  }
  const labels: TicketLabel[] = task.targetDate
    ? [{ key: TARGET_DATE_LABEL, value: task.targetDate }]
    : [];
  return createTicket(task.projectId, {
    title: task.title,
    description: task.description,
    labels,
    ...(task.priority && task.priority !== "none"
      ? { priority: priorityLevel(task.priority) }
      : {}),
  });
}

/** What answering a task's open ask on its ticket reads of the task. */
export type AnswerableTask = Pick<
  GlobalTask,
  "id" | "project_id" | "title" | "ask" | "needs_human"
>;

/** Reply to a task's open question; the comment answers it. */
export function replyToTask(task: AnswerableTask, text: string): Promise<unknown> {
  return commentOnTicket(task.project_id, task.id, text);
}

/**
 * Approve a task's open sign-off ask by recording the sign-off itself. A comment would
 * answer the ask without giving the sign-off, so one the caller can't give here fails.
 */
export async function approveTask(task: AnswerableTask): Promise<unknown> {
  const reason = task.ask?.reason;
  if (!reason || reason === "question") throw new Error("Nothing here to approve.");
  const signOffs = await getTicketSignOffs(task.project_id, task.id);
  const pending = signOffs.pending.find(
    (item) => item.id === reason && item.eligible && item.action === "approve",
  );
  // A commit sign-off sends no SHA: the server records the pull request's current head.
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
export async function holdTask(task: AnswerableTask): Promise<unknown> {
  const res = await authenticatedFetch(
    `/v1/projects/${encodeURIComponent(task.project_id)}/tickets/${encodeURIComponent(task.id)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        add_labels: [{ key: "needs-human", value: task.needs_human ?? "" }],
        comment: "On hold: not approved yet.",
      }),
      retryRateLimited: true,
      replaces: `factory-ticket:${task.id}:needs-human`,
    },
  );
  if (!res.ok) throw await apiErrorFromResponse(res);
  return res.json();
}

export const taskSubtaskKeys = {
  task: (projectId: string, ticketId: string) =>
    ["global-tasks", "sub-tasks", projectId, ticketId] as const,
};

function subtasksPath(projectId: string, ticketId: string): string {
  return `/v1/projects/${encodeURIComponent(projectId)}/tickets/${encodeURIComponent(ticketId)}/sub-tasks`;
}

async function subtaskRequest(
  path: string,
  method: string,
  body?: Record<string, unknown>,
  signal?: AbortSignal,
): Promise<TaskSubtasks> {
  const res = await authenticatedFetch(path, {
    method,
    signal,
    ...(body
      ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
      : {}),
  });
  if (!res.ok) throw await apiErrorFromResponse(res);
  return (await res.json()) as TaskSubtasks;
}

/** A task's sub-tasks in order, with the progress and state they give it. */
export function getTaskSubtasks(
  projectId: string,
  ticketId: string,
  signal?: AbortSignal,
): Promise<TaskSubtasks> {
  return subtaskRequest(subtasksPath(projectId, ticketId), "GET", undefined, signal);
}

/** Which sub-task an edit is for. */
export interface SubtaskTarget {
  child_ticket_id: string;
  child_project_id: string;
}

export function subtaskTarget(subtask: Subtask): SubtaskTarget {
  return { child_ticket_id: subtask.ticket_id, child_project_id: subtask.project_id };
}

/** Add a sub-task; it's filed on the task's board, and the agent's team decides who does it. */
export function addSubtask(
  projectId: string,
  ticketId: string,
  subtask: { title: string; position?: number; target_date?: string },
): Promise<TaskSubtasks> {
  return subtaskRequest(subtasksPath(projectId, ticketId), "POST", subtask);
}

/** Rename a sub-task, or set or clear (`""`) its target date. */
export function editSubtask(
  projectId: string,
  ticketId: string,
  target: SubtaskTarget,
  edit: { title?: string; target_date?: string },
): Promise<TaskSubtasks> {
  return subtaskRequest(subtasksPath(projectId, ticketId), "PATCH", { ...target, ...edit });
}

/** Drop a sub-task with a reason. Its ticket is kept, out of the task's count. */
export function dropSubtask(
  projectId: string,
  ticketId: string,
  target: SubtaskTarget,
  reason: string,
): Promise<TaskSubtasks> {
  return subtaskRequest(`${subtasksPath(projectId, ticketId)}/drop`, "POST", {
    ...target,
    reason,
  });
}

/** Move a sub-task to a position, counting from 0, in the task's order. */
export function moveSubtask(
  projectId: string,
  ticketId: string,
  target: SubtaskTarget,
  position: number,
): Promise<TaskSubtasks> {
  return subtaskRequest(`${subtasksPath(projectId, ticketId)}/move`, "POST", {
    ...target,
    position,
  });
}
