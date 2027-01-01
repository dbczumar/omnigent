import { useQuery } from "@tanstack/react-query";
import { CalendarClockIcon } from "lucide-react";
import { isTriggerPrompt } from "@/components/scheduled/triggerTemplates";
import { scheduledTaskKey, useDeleteScheduledTask } from "@/hooks/useScheduledTasks";
import { describeSchedule } from "@/lib/scheduleText";
import { getScheduledTask, ScheduledTaskApiError } from "@/lib/scheduledTasksApi";
import { Link } from "@/lib/routing";
import { cn } from "@/lib/utils";

/** How often an open chat re-reads its automation, so an agent's edit shows without a reload. */
const CHIP_REFRESH_MS = 15_000;

/** Phone controls meet the 44px touch floor; the desktop keeps the compact size. */
const TOUCH_TARGET_CLASS =
  "inline-flex min-h-[44px] items-center justify-center text-primary hover:underline sm:min-h-0";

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

export interface CreatedAutomation {
  id: string;
  name: string;
  schedule: string;
  /** The owner the create call reported; absent when the server didn't say. */
  ownerUserId?: string;
}

/**
 * The schedule in words, as the Tasks list words it. A recurrence rule never reaches the
 * page: if the words come back still carrying one, the chip says only that it's scheduled.
 */
export function scheduleWords(task: {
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
  if (watchesService) return "Runs when new items match";
  const words = describeSchedule(task.rrule, task.timezone);
  return /FREQ=/.test(words) ? "Scheduled" : words;
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/**
 * The automation a finished `sys_scheduled_task_create` call made, or `null` when it failed.
 * Native harnesses hand back MCP text content, so a `[{type: "text", text}]` wrapper is
 * unwrapped first.
 */
export function createdAutomation(output: string | null): CreatedAutomation | null {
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
  const task = value as Record<string, unknown>;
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

/** A read that 404s: the automation is gone, or the viewer can't see it. */
function isMissing(error: unknown): boolean {
  return error instanceof ScheduledTaskApiError && error.status === 404;
}

/** The automation as it is now, re-read on an interval; a missing one stops retrying. */
function useLiveAutomation(id: string) {
  return useQuery({
    queryKey: scheduledTaskKey(id),
    queryFn: () => getScheduledTask(id),
    refetchInterval: CHIP_REFRESH_MS,
    retry: (failureCount, error) => !isMissing(error) && failureCount < 2,
  });
}

/**
 * One line in an agent's reply for the automation it just made, with an undo, or that it just
 * changed. It keeps what its own turn did, so a later change shows on that turn's chip.
 */
export function AutomationChip({
  automation,
  updated = false,
  editHref,
  viewerId = null,
}: {
  automation: CreatedAutomation;
  /** The turn changed an existing automation; undoing that isn't deleting it. */
  updated?: boolean;
  /** Where Edit goes. Omitted, the chip has no Edit link. */
  editHref?: string;
  /** The signed-in person, to tell a missing automation from one owned by someone else. */
  viewerId?: string | null;
}) {
  const remove = useDeleteScheduledTask();
  // Read only to tell when the automation is gone.
  const live = useLiveAutomation(automation.id);
  const removed = remove.isSuccess;
  // The server 404s a task the viewer doesn't own as well as one already deleted,
  // so a 404 never reads as a confirmed removal.
  const missing = remove.error instanceof ScheduledTaskApiError && remove.error.status === 404;
  // A read that 404s is a deleted automation, unless the create call named someone else as
  // its owner: then the viewer simply can't see it.
  const gone = isMissing(live.error);
  const notYours =
    gone &&
    automation.ownerUserId !== undefined &&
    viewerId !== null &&
    automation.ownerUserId !== viewerId;
  const name = automation.name;
  const schedule = gone ? "" : automation.schedule;
  const outcome = removed
    ? "Removed"
    : gone
      ? notYours
        ? "Not found, or not yours"
        : "Deleted"
      : missing
        ? "Not found, or not yours to remove"
        : remove.isError
          ? "Couldn't undo"
          : "";
  const showActions = !(removed || missing || gone);
  return (
    <div
      className="my-1 flex max-w-full flex-wrap items-center gap-x-2 gap-y-0.5 rounded-2xl border bg-muted/40 px-3 py-1 text-sm sm:inline-flex"
      data-testid="automation-chip"
    >
      <CalendarClockIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="text-muted-foreground">{updated ? "Updated" : "Automation"}</span>
      <span
        className={cn("min-w-0 font-medium", (removed || (gone && !notYours)) && "line-through")}
      >
        {name}
      </span>
      {schedule ? <span className="min-w-0 text-muted-foreground">· {schedule}</span> : null}
      {showActions && (
        // On a phone each is a full-size tap target, apart, since Undo deletes at once.
        <span className="flex shrink-0 items-center gap-2">
          {editHref && (
            <Link to={editHref} className={TOUCH_TARGET_CLASS}>
              Edit
            </Link>
          )}
          {updated ? null : (
            <button
              type="button"
              className={cn(TOUCH_TARGET_CLASS, "disabled:opacity-50")}
              disabled={remove.isPending}
              aria-label={`Undo automation ${name}`}
              onClick={() => remove.mutate(automation.id)}
            >
              {remove.isPending ? "Undoing…" : "Undo"}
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
