// What an agent chat's activity tray shows: the agent's running tasks, the automations that
// watch a source for it, and the tasks those automations just filed.

import type { GlobalTask } from "@/lib/globalTasksApi";
import { relativeTime } from "@/lib/relativeTime";
import type { ScheduledTask, ScheduledTaskRun } from "@/lib/scheduledTasksApi";
import {
  isTriggerPrompt,
  TRIGGER_TEMPLATES,
  triggerPromptSource,
} from "@/components/scheduled/triggerTemplates";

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

/** The tasks the tray shows as running. The server never reports a done task as running. */
export function runningTasksOf(rows: readonly GlobalTask[]): GlobalTask[] {
  return rows.filter((row) => row.running === true && row.state !== "done");
}

/**
 * The tasks a watch's runs filed on the agent's board. A run that only added to a task that was
 * already open did not file a new one, so it doesn't count.
 */
export function tasksFiledByWatches(
  runsByWatch: readonly (readonly ScheduledTaskRun[])[],
  boardId: string,
): Set<string> {
  const filed = new Set<string>();
  for (const runs of runsByWatch) {
    for (const run of runs) {
      const ticket = run.agentTicket;
      if (ticket && !ticket.added && ticket.projectId === boardId) filed.add(ticket.id);
    }
  }
  return filed;
}
