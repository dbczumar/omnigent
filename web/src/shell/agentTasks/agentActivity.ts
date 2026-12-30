// What an agent chat's activity tray shows: the agent's running tasks, the automations that
// watch a source for it, and the tasks those automations just filed.

import type { GlobalTask } from "@/lib/globalTasksApi";
import { OMNI_AGENT_THREAD_LABEL } from "@/lib/omniAgentsApi";
import { relativeTime } from "@/lib/relativeTime";
import type { ScheduledTask, ScheduledTaskRun } from "@/lib/scheduledTasksApi";
import {
  decodeTriggerPrompt,
  isTriggerPrompt,
  slackChannels,
  slackTriggerChannels,
  TRIGGER_TEMPLATES,
  triggerPromptSource,
  triggerServiceName,
} from "@/components/scheduled/triggerTemplates";

/** The label the server gives a session that works a task; its value is that task's id. */
export const TICKET_WORKER_LABEL_KEY = "omnigent.factory_ticket_worker";
/** How long a task an automation filed stays "just filed" in the tray. */
export const JUST_FILED_MS = 24 * 60 * 60 * 1000;
/**
 * Chips the tray shows at once, running ones first, then watches, then just-filed tasks. The
 * rest wait for the overflow ticket; this keeps one row from growing without bound.
 */
export const TRAY_CHIP_LIMIT = 4;

/** A session as the tray reads it: which board it belongs to and its labels. */
interface SessionLabels {
  projectId?: string | null;
  labels?: Record<string, string> | null;
}

/**
 * The agent whose board a chat is, or null for a chat that isn't an agent's thread. An agent's
 * thread carries the agent's id as a label, and its project is the agent's board.
 */
export function agentBoardOfSession(session: SessionLabels | null | undefined): string | null {
  const agent = session?.labels?.[OMNI_AGENT_THREAD_LABEL];
  return agent ? (session?.projectId ?? agent) : null;
}

/**
 * A watch: an automation set up from a trigger template, which polls its source for new items
 * and continues one session. The same test as the server's `is_trigger_automation`.
 */
export function isWatchAutomation(task: ScheduledTask): boolean {
  return task.sessionMode === "continue" && isTriggerPrompt(task.prompt);
}

/** The watches an agent's board files, from automations that may be the agent's or not. */
export function watchesOfAgent(boardId: string, automations: readonly ScheduledTask[]) {
  return automations.filter((task) => task.omniAgentId === boardId && isWatchAutomation(task));
}

/** The source template a watch reads, or null for a prompt that names none. */
export function watchSourceOf(task: ScheduledTask) {
  const source = triggerPromptSource(task.prompt);
  return source === null ? null : TRIGGER_TEMPLATES[source];
}

/** Longest automation name a watch chip shows as its label, before it is cut short. */
const WATCH_NAME_LABEL_MAX = 24;

/**
 * A watch chip's source label: the service, e.g. "PagerDuty", or a Slack watch's channel, e.g.
 * "#general". A Slack watch with no named channel, such as a direct message, takes the service
 * name. A prompt with no known source falls back to the automation's own name, cut short.
 */
export function watchSourceLabel(task: ScheduledTask): string {
  const source = watchSourceOf(task);
  if (source === null) {
    const name = task.name;
    return name.length > WATCH_NAME_LABEL_MAX
      ? `${name.slice(0, WATCH_NAME_LABEL_MAX - 1)}…`
      : name;
  }
  const config = decodeTriggerPrompt(task.prompt);
  if (config !== null && slackTriggerChannels(config) !== null) {
    // A channel an ID names has no readable name, so only a "#name" entry is shown.
    const first = slackChannels(config.scope).split(", ")[0];
    if (first.startsWith("#")) return first;
  }
  return triggerServiceName(source.source);
}

/** The short age a watch was last checked, e.g. "2m", or null before its first check. */
export function checkedAgeLabel(lastCheckedAt: number | null | undefined, nowMs: number) {
  if (lastCheckedAt == null) return null;
  return relativeTime(lastCheckedAt * 1000, nowMs);
}

/** "just now", "12 min ago", "3 h ago" or "2 d ago", for when a running task started. */
export function startedAgoLabel(startedAtMs: number, nowMs: number): string {
  const minutes = Math.floor(Math.max(0, nowMs - startedAtMs) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.floor(hours / 24)} d ago`;
}

function isRunningSubTask(sub: GlobalTask): boolean {
  return sub.running === true && sub.state !== "done";
}

/**
 * The tasks the tray shows as running: a task whose own session runs, or one with a running
 * sub-task. A parent that only waits on its sub-tasks still counts as running through them.
 */
export function runningTasksOf(rows: readonly GlobalTask[]): GlobalTask[] {
  return rows.filter(
    (row) =>
      row.state !== "done" &&
      (row.running === true || (row.sub_tasks ?? []).some(isRunningSubTask)),
  );
}

/** A session that may be a worker of a task, and the task it was listed under. */
export interface WorkerRef {
  sessionId: string;
  ticketId: string;
}

/**
 * The worker sessions a running task can stop: its own sampled sessions and those of its
 * running sub-tasks, each with the task it was listed under. A session appears once.
 */
export function workerSessionsOf(row: GlobalTask): WorkerRef[] {
  const refs = new Map<string, string>();
  const add = (ticketId: string, sessionIds: readonly string[] | undefined) => {
    for (const sessionId of sessionIds ?? []) {
      if (!refs.has(sessionId)) refs.set(sessionId, ticketId);
    }
  };
  add(row.id, row.worker_session_ids);
  for (const sub of row.sub_tasks ?? []) {
    if (isRunningSubTask(sub)) add(sub.id, sub.worker_session_ids);
  }
  return [...refs].map(([sessionId, ticketId]) => ({ sessionId, ticketId }));
}

/**
 * Whether a session is the worker of *ticketId*, as the server labels it. The worker list is a
 * sample of a task's newest links, which can include a chat that isn't a worker, so a Stop
 * checks this label before it stops anything.
 */
export function isTicketWorkerOf(session: SessionLabels, ticketId: string): boolean {
  return session.labels?.[TICKET_WORKER_LABEL_KEY] === ticketId;
}

/**
 * The tasks a watch's runs filed on the agent's board in the last day. A run that only added to
 * a task that was already open did not file a new one, so it doesn't count.
 */
export function tasksFiledByWatches(
  runsByWatch: readonly (readonly ScheduledTaskRun[])[],
  boardId: string,
  nowMs: number,
): Set<string> {
  const filed = new Set<string>();
  const since = nowMs - JUST_FILED_MS;
  for (const runs of runsByWatch) {
    for (const run of runs) {
      const ticket = run.agentTicket;
      if (!ticket || ticket.added || ticket.projectId !== boardId) continue;
      if (run.scheduledAt * 1000 < since) continue;
      filed.add(ticket.id);
    }
  }
  return filed;
}
