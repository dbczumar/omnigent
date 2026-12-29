import type { GlobalTask } from "@/lib/globalTasksApi";
import { priorityRank } from "@/lib/ticketPriority";

export type FilterKey = "project" | "agent" | "state" | "requestedBy";
export type TaskFilters = Record<FilterKey, string[]>;
export type GroupBy = "state" | "project" | "agent";

export const EMPTY_TASK_FILTERS: TaskFilters = {
  project: [],
  agent: [],
  state: [],
  requestedBy: [],
};

/** The Project filter's value for tasks on no project's board (reserved for agent boards). */
export const NO_PROJECT = "__no_project__";
const NO_AGENT = "__no_agent__";
/** The State filter's value for an open task nobody has picked up. */
const NOT_STARTED = "not_started";
const CANCELED = "canceled";
/** The State filter's value, and the Tasks page's group key, for an open task flagged Stuck. */
export const STUCK_GROUP = "stuck";
const STUCK = STUCK_GROUP;
/** The key of the Tasks page's group of open tasks nobody has picked up. */
export const NOT_STARTED_GROUP = "not-started";

export interface FilterOption {
  value: string;
  label: string;
  count: number;
}

/** Whether a task is on a project's board; an agent's own board isn't a project. */
export function hasProject(task: GlobalTask): boolean {
  return !task.agent_id && !!task.project_id;
}

/** The Group by Project heading for agent tasks, which have no project. */
export const NO_PROJECT_GROUP_TITLE = "No project (agent tasks)";

function filterValue(task: GlobalTask, key: FilterKey): string {
  switch (key) {
    case "project":
      return (!task.agent_id && task.project_id) || NO_PROJECT;
    case "agent":
      // An agent is told apart by its board; a role or person by the name shown.
      if (task.agent_id) return `agent:${task.agent_id}`;
      return task.agent ? `name:${task.agent}` : NO_AGENT;
    case "state":
      if (task.state === "done") return task.canceled ? CANCELED : "done";
      if (task.stuck) return STUCK;
      return task.started === false ? NOT_STARTED : task.state;
    case "requestedBy":
      return task.requested_by ?? "";
  }
}

function filterLabel(task: GlobalTask, key: FilterKey): string {
  switch (key) {
    case "project":
      return (!task.agent_id && task.project_name) || "No project";
    case "agent":
      return task.agent ?? "Unassigned";
    case "state":
      if (task.state === "done") return task.canceled ? "Canceled" : "Done";
      if (task.stuck) return "Stuck";
      return task.started === false ? "Not started" : "In progress";
    case "requestedBy":
      return task.requested_by ?? "Unknown";
  }
}

/** Whether a task sits in the Done section, which folds away. */
function inDoneSection(task: GlobalTask): boolean {
  return task.state === "done" && !task.needs_you;
}

/**
 * Each filter's choices with how many rows the list shows for them; Project always offers "No
 * project". While Done is folded its tasks still offer their choices but aren't counted, except
 * under State, where Done and Canceled name those very tasks.
 */
export function filterOptions(
  tasks: GlobalTask[],
  { doneOpen }: { doneOpen: boolean },
): Record<FilterKey, FilterOption[]> {
  const result = {} as Record<FilterKey, FilterOption[]>;
  for (const key of ["project", "agent", "state", "requestedBy"] as FilterKey[]) {
    const seen = new Map<string, FilterOption>();
    for (const task of tasks) {
      const value = filterValue(task, key);
      const option = seen.get(value) ?? { value, label: filterLabel(task, key), count: 0 };
      if (doneOpen || key === "state" || !inDoneSection(task)) option.count += 1;
      seen.set(value, option);
    }
    if (key === "project" && !seen.has(NO_PROJECT)) {
      seen.set(NO_PROJECT, { value: NO_PROJECT, label: "No project", count: 0 });
    }
    result[key] = [...seen.values()].sort(
      (a, b) =>
        Number(a.value === NO_PROJECT) - Number(b.value === NO_PROJECT) ||
        a.label.localeCompare(b.label),
    );
  }
  return result;
}

/** Tasks matching every filter that has a value; values within one filter are alternatives. */
export function applyTaskFilters(tasks: GlobalTask[], filters: TaskFilters): GlobalTask[] {
  const active = (Object.keys(filters) as FilterKey[]).filter((key) => filters[key].length > 0);
  return tasks.filter((task) =>
    active.every((key) => filters[key].includes(filterValue(task, key))),
  );
}

/** Today as `YYYY-MM-DD` in local time, the form target dates are kept in. */
function localToday(): string {
  const now = new Date();
  const month = String(now.getMonth() + 1).padStart(2, "0");
  const day = String(now.getDate()).padStart(2, "0");
  return `${now.getFullYear()}-${month}-${day}`;
}

/** Whether an unfinished task's target date has passed. */
export function isOverdue(task: GlobalTask, today: string = localToday()): boolean {
  return task.state === "in_progress" && !!task.target_date && task.target_date < today;
}

/** How rows are ordered within each group; the Sort menu's choices. */
export type TaskSort = "default" | "priority" | "updated" | "created" | "target";

export const DEFAULT_TASK_SORT: TaskSort = "default";

export const TASK_SORT_OPTIONS: { value: TaskSort; label: string; detail?: string }[] = [
  {
    value: "default",
    label: "Default",
    detail: "What waits on you, then priority, then latest change",
  },
  { value: "priority", label: "Priority" },
  { value: "updated", label: "Last updated" },
  { value: "created", label: "Date created" },
  { value: "target", label: "Target date" },
];

export function isTaskSort(value: unknown): value is TaskSort {
  return TASK_SORT_OPTIONS.some((option) => option.value === value);
}

/** A task with no target date sorts after every dated one. */
const NO_TARGET_DATE = "9999-12-31";

/**
 * Within a group. By default: what waits on you, then by priority (Urgent, High, Medium,
 * Low and none), then the most recently moved. By priority, the same without lifting what
 * waits on you. By last updated or date created: newest first. By target date: the
 * nearest first, undated last, then by priority.
 */
export function compareTasks(
  a: GlobalTask,
  b: GlobalTask,
  sort: TaskSort = DEFAULT_TASK_SORT,
): number {
  if (sort === "default" && a.needs_you !== b.needs_you) return a.needs_you ? -1 : 1;
  const byPriority = priorityRank(a.priority) - priorityRank(b.priority);
  const byUpdated = b.updated_at - a.updated_at;
  switch (sort) {
    case "updated":
      return byUpdated || byPriority;
    case "created":
      return b.created_at - a.created_at || byUpdated;
    case "target": {
      const aDate = a.target_date ?? NO_TARGET_DATE;
      const bDate = b.target_date ?? NO_TARGET_DATE;
      if (aDate !== bDate) return aDate < bDate ? -1 : 1;
      return byPriority || byUpdated;
    }
    case "default":
    case "priority":
      return byPriority || byUpdated;
  }
}

export interface TaskGroups {
  needsYou: GlobalTask[];
  active: { key: string; title: string; tasks: GlobalTask[] }[];
  done: GlobalTask[];
}

/**
 * Needs you always comes first, whatever the grouping; then in-progress tasks grouped by
 * state, project or agent, each in *sort* order; done tasks fold away at the bottom, the
 * most recently finished first whatever the sort.
 */
export function groupTasks(
  tasks: GlobalTask[],
  groupBy: GroupBy,
  sort: TaskSort = DEFAULT_TASK_SORT,
): TaskGroups {
  const bySort = (a: GlobalTask, b: GlobalTask) => compareTasks(a, b, sort);
  const needsYou = tasks.filter((task) => task.needs_you).sort(bySort);
  const rest = tasks.filter((task) => !task.needs_you);
  // A done task last moved when it finished.
  const done = tasks.filter(inDoneSection).sort((a, b) => b.updated_at - a.updated_at);
  const inProgress = rest.filter((task) => task.state !== "done").sort(bySort);
  if (groupBy === "state") {
    // A flagged task reads as Stuck wherever it shows, so it isn't listed as not started.
    const stuck = inProgress.filter((task) => task.stuck);
    const started = inProgress.filter((task) => !task.stuck && task.started !== false);
    const notStarted = inProgress.filter((task) => !task.stuck && task.started === false);
    return {
      needsYou,
      active: [
        ...(stuck.length ? [{ key: STUCK, title: "Stuck", tasks: stuck }] : []),
        ...(started.length ? [{ key: "in-progress", title: "In progress", tasks: started }] : []),
        ...(notStarted.length
          ? [{ key: NOT_STARTED_GROUP, title: "Not started", tasks: notStarted }]
          : []),
      ],
      done,
    };
  }
  const byKey = new Map<string, { key: string; title: string; tasks: GlobalTask[] }>();
  for (const task of inProgress) {
    const key = groupBy === "project" ? filterValue(task, "project") : filterValue(task, "agent");
    const title =
      groupBy !== "project"
        ? filterLabel(task, "agent")
        : key === NO_PROJECT
          ? NO_PROJECT_GROUP_TITLE
          : filterLabel(task, "project");
    const group = byKey.get(key) ?? { key, title, tasks: [] };
    group.tasks.push(task);
    byKey.set(key, group);
  }
  return {
    needsYou,
    // Agent tasks, with no project, come after the projects.
    active: [...byKey.values()].sort(
      (a, b) =>
        Number(a.key === NO_PROJECT) - Number(b.key === NO_PROJECT) ||
        a.title.localeCompare(b.title),
    ),
    done,
  };
}
