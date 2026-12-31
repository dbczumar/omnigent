import { CalendarClockIcon } from "lucide-react";
import { Link } from "@/lib/routing";
import { describeSchedule } from "@/lib/scheduleText";
import { isTriggerPrompt } from "@/components/scheduled/triggerTemplates";
import {
  isScheduledTaskMissing,
  useDeleteScheduledTask,
  useLiveScheduledTask,
} from "@/hooks/useScheduledTasks";
import { getCurrentUserId } from "@/lib/identity";
import { ScheduledTaskApiError } from "@/lib/scheduledTasksApi";
import { cn } from "@/lib/utils";

/** How often an open chat re-reads its automation, so an agent's edit shows without a reload. */
const CHIP_REFRESH_MS = 15_000;

/** The tool an agent calls to make an automation, under each harness's naming. */
export const SCHEDULED_TASK_CREATE_NAMES = new Set([
  "sys_scheduled_task_create",
  "mcp__omnigent__sys_scheduled_task_create",
]);

/** The tool an agent calls to change an automation, under each harness's naming. */
export const SCHEDULED_TASK_UPDATE_NAMES = new Set([
  "sys_scheduled_task_update",
  "mcp__omnigent__sys_scheduled_task_update",
]);

/** The tool a person's task hand-off runs; its result carries the task's check-in, if any. */
export const CHECK_IN_TOOL_NAMES = new Set([
  "omni_task_record",
  "mcp__omnigent__omni_task_record",
  // Omni agents reach it through the factory's MCP server.
  "omnigent_factory__omni_task_record",
  "mcp__omnigent___omnigent_factory__omni_task_record",
]);

export interface CreatedAutomation {
  id: string;
  name: string;
  schedule: string;
  /** The owner the create call reported; absent when the server didn't say. */
  ownerUserId?: string;
}

/** The schedule in words, as the Tasks list words it. */
function scheduleWords(task: {
  rrule: string | null;
  timezone?: string;
  prompt?: string;
  sessionMode?: string;
}): string {
  // A watched service's checks run on a schedule the person never set, as the row shows.
  const watchesService =
    task.sessionMode === "continue" &&
    typeof task.prompt === "string" &&
    isTriggerPrompt(task.prompt);
  return watchesService ? "Runs when new items match" : describeSchedule(task.rrule, task.timezone);
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/**
 * A tool's JSON object result, or `null`. Native harnesses hand back MCP text content, so a
 * `[{type: "text", text}]` wrapper is unwrapped first.
 */
function toolResult(output: string | null): Record<string, unknown> | null {
  if (output === null) return null;
  let value = parseJson(output);
  if (Array.isArray(value)) {
    const text = value.find(
      (part): part is { text: string } =>
        typeof part === "object" && part !== null && typeof part.text === "string",
    );
    value = text ? parseJson(text.text) : null;
  }
  if (typeof value !== "object" || value === null) return null;
  return value as Record<string, unknown>;
}

/** A check-in's rule in words, as the chat names it: "every 15 min", "every hour". */
export function checkInWords(rrule: string | null, timezone?: string): string {
  const fields: Record<string, string> = {};
  for (const part of (rrule ?? "").split(";")) {
    const [key, value] = part.split("=");
    if (key && value !== undefined) fields[key] = value;
  }
  const count = Number(fields.INTERVAL ?? "1");
  if (Number.isInteger(count) && count >= 1) {
    if (fields.FREQ === "MINUTELY") return count === 1 ? "every minute" : `every ${count} min`;
    if (fields.FREQ === "HOURLY") return count === 1 ? "every hour" : `every ${count} hours`;
  }
  return describeSchedule(rrule, timezone);
}

/**
 * The automation a finished `sys_scheduled_task_create` call made, or `null`
 * when it failed.
 */
export function createdAutomation(output: string | null): CreatedAutomation | null {
  const task = toolResult(output);
  if (task === null) return null;
  if (typeof task.id !== "string" || typeof task.name !== "string" || "error" in task) return null;
  return {
    id: task.id,
    name: task.name,
    schedule: scheduleWords({
      rrule: typeof task.rrule === "string" ? task.rrule : null,
      timezone: typeof task.timezone === "string" ? task.timezone : undefined,
      prompt: typeof task.prompt === "string" ? task.prompt : undefined,
      sessionMode: typeof task.session_mode === "string" ? task.session_mode : undefined,
    }),
    ownerUserId: typeof task.owner_user_id === "string" ? task.owner_user_id : undefined,
  };
}

/**
 * The check-in a task hand-off made, as the chip reads it, or `null` when it made none.
 */
export function checkInAutomation(output: string | null): CreatedAutomation | null {
  const check = toolResult(output)?.check_in;
  if (typeof check !== "object" || check === null) return null;
  const task = check as Record<string, unknown>;
  if (typeof task.id !== "string") return null;
  return {
    id: task.id,
    name: typeof task.name === "string" ? task.name : "",
    schedule: checkInWords(
      typeof task.rrule === "string" ? task.rrule : null,
      typeof task.timezone === "string" ? task.timezone : undefined,
    ),
    ownerUserId: typeof task.owner_user_id === "string" ? task.owner_user_id : undefined,
  };
}

/**
 * One line in an agent's reply for the automation it just made, with an undo, or that it
 * just changed. It keeps what its own turn did, so a later change shows on that turn's chip.
 */
export function AutomationChip({
  automation,
  updated = false,
  checkIn = false,
}: {
  automation: CreatedAutomation;
  /** The turn changed an existing automation; undoing that isn't deleting it. */
  updated?: boolean;
  /** The task's check-in: it reads "Checking in every 15 min", and Stop ends it. */
  checkIn?: boolean;
}) {
  const remove = useDeleteScheduledTask();
  // Read only to tell when the automation is gone.
  const live = useLiveScheduledTask(automation.id, CHIP_REFRESH_MS);
  const removed = remove.isSuccess;
  // The server 404s a task the viewer doesn't own as well as one already deleted,
  // so a 404 never reads as a confirmed removal.
  const missing = remove.error instanceof ScheduledTaskApiError && remove.error.status === 404;
  // A read that 404s is a deleted automation, unless the create call named someone
  // else as its owner: then the viewer simply can't see it.
  const gone = isScheduledTaskMissing(live.error);
  const viewerId = getCurrentUserId();
  const notYours =
    gone &&
    automation.ownerUserId !== undefined &&
    viewerId !== null &&
    automation.ownerUserId !== viewerId;
  const name = automation.name;
  const schedule = gone ? "" : automation.schedule;
  const outcome = removed
    ? checkIn
      ? "Stopped"
      : "Removed"
    : gone
      ? notYours
        ? "Not found, or not yours"
        : "Deleted"
      : missing
        ? "Not found, or not yours to remove"
        : remove.isError
          ? "Couldn't undo"
          : "";
  return (
    <div
      className="my-1 flex max-w-full flex-wrap items-center gap-x-2 gap-y-0.5 rounded-2xl border bg-muted/40 px-3 py-1 text-sm sm:inline-flex"
      data-testid="automation-chip"
    >
      <CalendarClockIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="text-muted-foreground">
        {checkIn ? "Checking in" : updated ? "Updated" : "Automation"}
      </span>
      {checkIn ? null : (
        <span
          className={cn("min-w-0 font-medium", (removed || (gone && !notYours)) && "line-through")}
        >
          {name}
        </span>
      )}
      {schedule ? (
        <span className="min-w-0 text-muted-foreground">
          {checkIn ? schedule : `· ${schedule}`}
        </span>
      ) : null}
      {removed || missing || gone ? null : (
        // On a phone each is a full-size tap target, apart, since Undo deletes at once.
        <span className="flex shrink-0 items-center gap-2">
          <Link
            to={`/automations/${encodeURIComponent(automation.id)}`}
            className="mobile-touch-target inline-flex items-center justify-center text-primary hover:underline"
          >
            Edit
          </Link>
          {updated ? null : (
            <button
              type="button"
              className="mobile-touch-target inline-flex items-center justify-center text-primary hover:underline disabled:opacity-50"
              disabled={remove.isPending}
              aria-label={checkIn ? "Stop checking in" : `Undo automation ${name}`}
              onClick={() => remove.mutate(automation.id)}
            >
              {checkIn
                ? remove.isPending
                  ? "Stopping…"
                  : "Stop"
                : remove.isPending
                  ? "Undoing…"
                  : "Undo"}
            </button>
          )}
        </span>
      )}
      {/* Mounted from the start so screen readers announce the outcome. */}
      <span
        role="status"
        className={cn(
          "shrink-0 empty:hidden",
          remove.isError && !missing && !gone ? "text-destructive" : "text-muted-foreground",
        )}
      >
        {outcome}
      </span>
    </div>
  );
}
