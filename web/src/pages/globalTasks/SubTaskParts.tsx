import { ChevronDownIcon, ChevronRightIcon } from "lucide-react";

import type { GlobalTask } from "@/lib/globalTasksApi";

/** How many of a task's listed sub-tasks are done, or null when it has none. */
export function subTaskCount(task: GlobalTask): { done: number; total: number } | null {
  // A canceled sub-task is neither left to do nor done.
  const subTasks = (task.sub_tasks ?? []).filter((subTask) => !subTask.canceled);
  if (subTasks.length === 0) return null;
  return {
    done: subTasks.filter((subTask) => subTask.state === "done").length,
    total: subTasks.length,
  };
}

/** The arrow in a row's left margin that opens its sub-tasks under it. */
export function SubTaskToggle({
  task,
  open,
  onOpenChange,
}: {
  task: GlobalTask;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const Icon = open ? ChevronDownIcon : ChevronRightIcon;
  return (
    <button
      type="button"
      aria-expanded={open}
      aria-label={`Sub-tasks: ${task.title}`}
      data-testid={`task-row-sub-tasks-toggle-${task.id}`}
      className="mobile-hit-area relative grid size-[18px] place-items-center rounded text-muted-foreground hover:bg-border-weak"
      onClick={(event) => {
        // The row opens the task; the arrow only opens its sub-tasks.
        event.stopPropagation();
        onOpenChange(!open);
      }}
      onKeyDown={(event) => event.stopPropagation()}
    >
      <Icon className="size-3.5" aria-hidden="true" />
    </button>
  );
}

/** "1/3" after the title: done of the sub-tasks listed under it. */
export function SubTaskCount({
  task,
  done,
  total,
}: {
  task: GlobalTask;
  done: number;
  total: number;
}) {
  return (
    <span
      className="ml-2 shrink-0 text-xs font-normal text-foreground-tertiary tabular-nums"
      aria-label={`${done} of ${total} sub-tasks done`}
      data-testid={`task-row-sub-task-count-${task.id}`}
    >
      {done}/{total}
    </span>
  );
}
