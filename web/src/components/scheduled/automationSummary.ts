import { describeOmnigentEventTrigger } from "@/lib/omnigentEventTriggers";
import { describeSchedule, formatNextRunAt } from "@/lib/scheduleText";
import type { ScheduledTask } from "@/lib/scheduledTasksApi";
import { isTriggerPrompt, triggerWatchSummary } from "./triggerTemplates";

type SummaryFields = Pick<
  ScheduledTask,
  "prompt" | "rrule" | "timezone" | "triggerConfig" | "sessionMode" | "nextRunAt"
>;

/** Whether an automation runs when new items match, rather than on a clock. */
export function runsOnMatches(task: SummaryFields): boolean {
  return task.sessionMode === "continue" && isTriggerPrompt(task.prompt);
}

/**
 * What an automation watches or when it runs, as its Automations row says it: an event
 * trigger's events, a trigger prompt's watch, or the schedule.
 */
export function automationScheduleSummary(task: SummaryFields): string {
  if (task.triggerConfig) return describeOmnigentEventTrigger(task.triggerConfig);
  if (runsOnMatches(task)) return triggerWatchSummary(task.prompt) ?? "Runs when new items match";
  return describeSchedule(task.rrule, task.timezone);
}

/**
 * When a scheduled automation runs next ("in 3 hours"), from the server's armed time. Null for
 * one that runs on events or matches, or isn't armed.
 */
export function automationNextRun(task: SummaryFields, now: Date): string | null {
  if (task.triggerConfig || runsOnMatches(task)) return null;
  return formatNextRunAt(task.nextRunAt, now);
}
