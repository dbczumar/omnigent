import { CalendarClockIcon } from "lucide-react";
import { Link } from "@/lib/routing";
import { describeSchedule } from "@/lib/scheduleText";
import { isTriggerPrompt } from "@/components/scheduled/triggerTemplates";
import { useDeleteScheduledTask } from "@/hooks/useScheduledTasks";
import { ScheduledTaskApiError } from "@/lib/scheduledTasksApi";
import { cn } from "@/lib/utils";

/** The tool an agent calls to make an automation, under each harness's naming. */
export const SCHEDULED_TASK_CREATE_NAMES = new Set([
  "sys_scheduled_task_create",
  "mcp__omnigent__sys_scheduled_task_create",
]);

export interface CreatedAutomation {
  id: string;
  name: string;
  schedule: string;
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

/**
 * The automation a finished `sys_scheduled_task_create` call made, or `null`
 * when it failed. Native harnesses hand back MCP text content, so a
 * `[{type: "text", text}]` wrapper is unwrapped first.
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
  // A watched service's checks run on a schedule the person never set, as the row shows.
  const watchesService =
    task.session_mode === "continue" &&
    typeof task.prompt === "string" &&
    isTriggerPrompt(task.prompt);
  return {
    id: task.id,
    name: task.name,
    schedule: watchesService
      ? "Runs when new items match"
      : describeSchedule(
          typeof task.rrule === "string" ? task.rrule : null,
          typeof task.timezone === "string" ? task.timezone : undefined,
        ),
  };
}

/** One line in an agent's reply for the automation it just made, with an undo. */
export function AutomationChip({ automation }: { automation: CreatedAutomation }) {
  const remove = useDeleteScheduledTask();
  const removed = remove.isSuccess;
  // The server 404s a task the viewer doesn't own as well as one already deleted,
  // so a 404 never reads as a confirmed removal.
  const missing = remove.error instanceof ScheduledTaskApiError && remove.error.status === 404;
  const outcome = removed
    ? "Removed"
    : missing
      ? "Not found, or not yours to remove"
      : remove.isError
        ? "Couldn't undo"
        : "";
  return (
    <div
      className="my-1 flex max-w-full flex-wrap items-center gap-x-2 gap-y-0.5 rounded-2xl border bg-muted/40 px-3 py-1 text-sm sm:inline-flex sm:flex-nowrap sm:rounded-full"
      data-testid="automation-chip"
    >
      <CalendarClockIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="text-muted-foreground">Automation</span>
      <span className={cn("min-w-0 font-medium sm:truncate", removed && "line-through")}>
        {automation.name}
      </span>
      {automation.schedule ? (
        <span className="min-w-0 text-muted-foreground sm:truncate">· {automation.schedule}</span>
      ) : null}
      {removed || missing ? null : (
        // On a phone each is a full-size tap target, apart, since Undo deletes at once.
        <span className="flex shrink-0 items-center gap-2">
          <Link
            to={`/automations/${encodeURIComponent(automation.id)}`}
            className="mobile-touch-target inline-flex items-center justify-center text-primary hover:underline"
          >
            Edit
          </Link>
          <button
            type="button"
            className="mobile-touch-target inline-flex items-center justify-center text-primary hover:underline disabled:opacity-50"
            disabled={remove.isPending}
            aria-label={`Undo automation ${automation.name}`}
            onClick={() => remove.mutate(automation.id)}
          >
            {remove.isPending ? "Undoing…" : "Undo"}
          </button>
        </span>
      )}
      {/* Mounted from the start so screen readers announce the outcome. */}
      <span
        role="status"
        className={cn(
          "shrink-0 empty:hidden",
          remove.isError && !missing ? "text-destructive" : "text-muted-foreground",
        )}
      >
        {outcome}
      </span>
    </div>
  );
}
