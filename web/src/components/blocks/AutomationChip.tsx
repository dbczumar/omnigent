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
  // A reloaded chat still shows the chip; an automation already gone counts as undone.
  const gone =
    remove.isSuccess ||
    (remove.error instanceof ScheduledTaskApiError && remove.error.status === 404);
  return (
    <div
      className="my-1 flex max-w-full flex-wrap items-center gap-x-2 gap-y-0.5 rounded-2xl border bg-muted/40 px-3 py-1 text-sm sm:inline-flex sm:flex-nowrap sm:rounded-full"
      data-testid="automation-chip"
    >
      <CalendarClockIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="text-muted-foreground">Automation</span>
      <span className={cn("min-w-0 font-medium sm:truncate", gone && "line-through")}>
        {automation.name}
      </span>
      {automation.schedule ? (
        <span className="min-w-0 text-muted-foreground sm:truncate">· {automation.schedule}</span>
      ) : null}
      {gone ? (
        <span className="shrink-0 text-muted-foreground" role="status">
          Removed
        </span>
      ) : (
        <span className="flex shrink-0 items-center gap-2">
          <Link
            to={`/automations/${encodeURIComponent(automation.id)}`}
            className="text-primary hover:underline"
          >
            Edit
          </Link>
          <button
            type="button"
            className="text-primary hover:underline disabled:opacity-50"
            disabled={remove.isPending}
            onClick={() => remove.mutate(automation.id)}
          >
            {remove.isPending ? "Undoing…" : "Undo"}
          </button>
          {remove.isError ? (
            <span className="text-destructive" role="alert">
              Couldn't undo
            </span>
          ) : null}
        </span>
      )}
    </div>
  );
}
