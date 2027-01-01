import {
  isNotStarted,
  type GlobalTask,
  type RecoveryAsk,
  type RecoveryTaskRef,
} from "@/lib/globalTasksApi";
import { priorityRank } from "@/lib/ticketPriority";
import { isKnownSourceKind, sourceKindName } from "@/pages/globalTasks/TaskSourceMark";
import { rowSourceOf } from "@/pages/globalTasks/taskSource";
import { ASSIGNEE_LABEL, labelText } from "@/projectHome/factoryTicketLabels";
import { AGENT_BOOKKEEPING_LABELS, TASK_SOURCE_LABELS } from "@/pages/globalTasks/taskLabels";

export type FilterKey =
  "project" | "agent" | "state" | "requestedBy" | "category" | "source" | "label";
/** The goal filter is one goal's id, or null for every task. */
export type TaskFilters = Record<FilterKey, string[]> & { goal: string | null };
export type GroupBy = "state" | "project" | "agent";

export const EMPTY_TASK_FILTERS: TaskFilters = {
  project: [],
  agent: [],
  state: [],
  requestedBy: [],
  category: [],
  source: [],
  label: [],
  goal: null,
};

/** Every filter, in the Filter menu's order. */
export const FILTER_KEYS: FilterKey[] = [
  "category",
  "label",
  "source",
  "project",
  "agent",
  "state",
  "requestedBy",
];

/** The task's category label; the Category filter has it, so the Label filter leaves it out. */
export const CATEGORY_LABEL = "category";
export const NO_CATEGORY = "__no_category__";

/** The Project filter's value for tasks on no project's board (reserved for agent boards). */
export const NO_PROJECT = "__no_project__";
const NO_AGENT = "__no_agent__";
/** The State filter's value for an open task nobody has picked up. */
const NOT_STARTED = "not_started";
const CANCELED = "canceled";

export interface FilterOption {
  value: string;
  label: string;
  count: number;
}

export type FilterOptions = Record<FilterKey, FilterOption[]> & { goal: FilterOption[] };

/** The goal a task advances, by id; older servers omit both fields. */
function goalOf(task: GlobalTask): { id: string; title: string } | null {
  const id = task.goal_id ?? task.goal?.id;
  if (!id) return null;
  return { id, title: task.goal?.title || id };
}

/** Whether the task is done or canceled; a typed lifecycle decides it, else the legacy state. */
export function isFinished(task: GlobalTask): boolean {
  if (task.lifecycle_state)
    return task.lifecycle_state === "done" || task.lifecycle_state === "canceled";
  return task.state === "done";
}

function isCanceled(task: GlobalTask): boolean {
  if (task.lifecycle_state) return task.lifecycle_state === "canceled";
  return task.state === "done" && !!task.canceled;
}

/** Whether a typed lifecycle says the task waits on the viewer: a question, or a stall. */
function lifecycleWaitsOnUser(task: GlobalTask): boolean {
  return (
    !isFinished(task) &&
    (task.lifecycle_state === "waiting_on_user" || task.lifecycle_state === "stuck")
  );
}

/** Whether a task is on a project's board; an agent's own board isn't a project. */
export function hasProject(task: GlobalTask): boolean {
  return !task.agent_id && !!task.project_id;
}

/** The Group by Project heading for agent tasks, which have no project. */
export const NO_PROJECT_GROUP_TITLE = "No project (agent tasks)";

/** Labels the Label filter offers: the Agent, Category and Source filters already cover theirs. */
function filterableLabels(task: GlobalTask) {
  return (task.labels ?? []).filter(
    (label) =>
      label.key !== CATEGORY_LABEL &&
      label.key !== ASSIGNEE_LABEL &&
      !TASK_SOURCE_LABELS.has(label.key) &&
      !AGENT_BOOKKEEPING_LABELS.has(label.key),
  );
}

/** A task's values under *key*: one for most filters, one per label under Label. */
function filterValues(task: GlobalTask, key: FilterKey): { value: string; label: string }[] {
  if (key === "label") {
    return filterableLabels(task).map((label) => ({
      value: `${label.key}=${label.value}`,
      label: labelText(label),
    }));
  }
  if (key === "category") {
    const category = task.category?.trim();
    // Categories that differ only in case or spacing are one, as the server matches them.
    return [
      category
        ? { value: category.split(/\s+/).join(" ").toLowerCase(), label: category }
        : { value: NO_CATEGORY, label: "No category" },
    ];
  }
  if (key === "source") {
    // A task with no source, or an older "via" label naming none, is under no kind.
    const kind = rowSourceOf(task)?.kind;
    return kind && isKnownSourceKind(kind) ? [{ value: kind, label: sourceKindName(kind) }] : [];
  }
  return [{ value: filterValue(task, key), label: filterLabel(task, key) }];
}

type SingleValueKey = Exclude<FilterKey, "category" | "source" | "label">;

function filterValue(task: GlobalTask, key: SingleValueKey): string {
  switch (key) {
    case "project":
      return (!task.agent_id && task.project_id) || NO_PROJECT;
    case "agent":
      // An agent is told apart by its board; a role or person by the name shown.
      if (task.agent_id) return `agent:${task.agent_id}`;
      return task.agent ? `name:${task.agent}` : NO_AGENT;
    case "state":
      if (isFinished(task)) return isCanceled(task) ? CANCELED : "done";
      // A newer server's "needs_you" is open work too; Needs you is its own group.
      return isNotStarted(task) ? NOT_STARTED : "in_progress";
    case "requestedBy":
      return task.requested_by ?? "";
  }
}

function filterLabel(task: GlobalTask, key: SingleValueKey): string {
  switch (key) {
    case "project":
      return (!task.agent_id && task.project_name) || "No project";
    case "agent":
      return task.agent ?? "Unassigned";
    case "state":
      if (isFinished(task)) return isCanceled(task) ? "Canceled" : "Done";
      return isNotStarted(task) ? "To do" : "In progress";
    case "requestedBy":
      return task.requested_by ?? "Unknown";
  }
}

/** Whether a task sits in the Done section, which folds away. */
function inDoneSection(task: GlobalTask): boolean {
  return isFinished(task) && !task.needs_you;
}

/**
 * Each filter's choices with how many rows the list shows for them, including "No project". While
 * Done is folded its tasks aren't counted, except under State, where Done and Canceled name those
 * very tasks. The menu hides a choice that counts 0 unless it's picked.
 */
export function filterOptions(
  tasks: GlobalTask[],
  { doneOpen }: { doneOpen: boolean },
): FilterOptions {
  const result = {} as FilterOptions;
  for (const key of FILTER_KEYS) {
    const seen = new Map<string, FilterOption>();
    for (const task of tasks) {
      for (const { value, label } of filterValues(task, key)) {
        const option = seen.get(value) ?? { value, label, count: 0 };
        if (doneOpen || key === "state" || !inDoneSection(task)) option.count += 1;
        seen.set(value, option);
      }
    }
    if (key === "project" && !seen.has(NO_PROJECT)) {
      seen.set(NO_PROJECT, { value: NO_PROJECT, label: "No project", count: 0 });
    }
    // "No project" and "No category" come last.
    const last = (option: FilterOption) =>
      Number(option.value === NO_PROJECT || option.value === NO_CATEGORY);
    // Categories and sources read as where most of the work is, so the biggest leads.
    const byCount = (a: FilterOption, b: FilterOption) =>
      key === "category" || key === "source" ? b.count - a.count : 0;
    result[key] = [...seen.values()].sort(
      (a, b) => last(a) - last(b) || byCount(a, b) || a.label.localeCompare(b.label),
    );
  }
  const goals = new Map<string, FilterOption>();
  for (const task of tasks) {
    const goal = goalOf(task);
    if (!goal) continue;
    const option = goals.get(goal.id) ?? { value: goal.id, label: goal.title, count: 0 };
    if (doneOpen || !inDoneSection(task)) option.count += 1;
    goals.set(goal.id, option);
  }
  result.goal = [...goals.values()].sort((a, b) => a.label.localeCompare(b.label));
  return result;
}

/** Tasks matching every filter that has a value; values within one filter are alternatives. */
export function applyTaskFilters(tasks: GlobalTask[], filters: TaskFilters): GlobalTask[] {
  const active = FILTER_KEYS.filter((key) => filters[key].length > 0);
  return tasks.filter(
    (task) =>
      (filters.goal === null || goalOf(task)?.id === filters.goal) &&
      active.every((key) =>
        filterValues(task, key).some(({ value }) => filters[key].includes(value)),
      ),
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
  return !isFinished(task) && !!task.target_date && task.target_date < today;
}

/** How rows are ordered within each group; the Sort menu's choices. */
export type TaskSort = "default" | "priority" | "updated" | "created" | "target";

export const DEFAULT_TASK_SORT: TaskSort = "default";

export const TASK_SORT_OPTIONS: { value: TaskSort; label: string; detail?: string }[] = [
  {
    value: "default",
    label: "Default",
    detail: "Needs you first, then priority, then latest change",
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
 * Within a group. By default: Urgent, High, Medium, Low and none, then the most recently
 * moved. By priority: the same. By last updated or date created: newest first. By target
 * date: the nearest first, undated last, then by priority.
 */
export function compareTasks(
  a: GlobalTask,
  b: GlobalTask,
  sort: TaskSort = DEFAULT_TASK_SORT,
): number {
  const byPriority = priorityRank(a.priority) - priorityRank(b.priority);
  const byUpdated = b.updated_at - a.updated_at;
  // Ties fall to the oldest task, so the order holds from one load to the next.
  const byOldest = a.created_at - b.created_at;
  switch (sort) {
    case "updated":
      return byUpdated || byPriority || byOldest;
    case "created":
      return b.created_at - a.created_at || byUpdated || byOldest;
    case "target": {
      const aDate = a.target_date ?? NO_TARGET_DATE;
      const bDate = b.target_date ?? NO_TARGET_DATE;
      if (aDate !== bDate) return aDate < bDate ? -1 : 1;
      return byPriority || byUpdated || byOldest;
    }
    case "default":
    case "priority":
      return byPriority || byUpdated || byOldest;
  }
}

/** Causes that are one problem for a whole agent, so each is asked once, on its oldest task. */
const AGENT_WIDE_CAUSES: ReadonlySet<string> = new Set(["not_started", "still_down"]);

export interface ActiveTaskGroup {
  key: string;
  title: string;
  state: "in-progress" | "to-do";
  /** What the group gathers: only a state group's header shows a state icon. */
  kind: "state" | "project" | "agent";
  tasks: GlobalTask[];
}

export interface TaskGroups {
  /** The recovery ask each stalled task is answered through, by `recoveryKey`. */
  recoveries: ReadonlyMap<string, RecoveryAsk>;
  /** How many listed open tasks each recovery ask covers, an agent-wide one's included. */
  tasksPerAsk: ReadonlyMap<RecoveryAsk, number>;
  needsYou: GlobalTask[];
  /** Open groups; a To do group holds work nobody has picked up, the rest is in progress. */
  active: ActiveTaskGroup[];
  done: GlobalTask[];
}

function refMatches(ref: RecoveryTaskRef, task: GlobalTask): boolean {
  return typeof ref === "string"
    ? ref === task.id
    : ref.ticket_id === task.id && ref.project_id === task.project_id;
}

/** A task's key in `TaskGroups.recoveries`: ticket ids are unique only within a board. */
export function recoveryKey(task: Pick<GlobalTask, "project_id" | "id">): string {
  return `${task.project_id}\u0000${task.id}`;
}

/**
 * The recovery ask each open task's stall is answered through. A stall needs the requester,
 * so its task is a Needs you row like any other; answering acts on every task the ask covers.
 * A not-started or still-down ask is one cause for a whole agent, so it's asked once, on the
 * oldest task it covers; the others stay where they'd be.
 */
export function recoveryAsksByTask(
  tasks: GlobalTask[],
  asks: readonly RecoveryAsk[],
): Map<string, RecoveryAsk> {
  const asked = new Set<RecoveryAsk>();
  const byTask = new Map<string, RecoveryAsk>();
  const oldestTaskFirst = [...tasks].sort(
    (a, b) => a.created_at - b.created_at || a.id.localeCompare(b.id),
  );
  for (const [key, ask] of tasksCoveredByAsks(oldestTaskFirst, asks)) {
    if (AGENT_WIDE_CAUSES.has(ask.cause.kind)) {
      if (asked.has(ask)) continue;
      asked.add(ask);
    }
    byTask.set(key, ask);
  }
  return byTask;
}

/** The recovery ask covering each listed open task, in *tasks*' order. */
function tasksCoveredByAsks(
  tasks: GlobalTask[],
  asks: readonly RecoveryAsk[],
): Map<string, RecoveryAsk> {
  const byTask = new Map<string, RecoveryAsk>();
  const byId = new Map(asks.map((ask) => [ask.id, ask]));
  const oldestFirst = [...asks].sort((a, b) => a.raised_at - b.raised_at);
  for (const task of tasks) {
    if (isFinished(task)) continue;
    // The ask the task names is its own; otherwise the oldest ask that lists it.
    const named = task.ask?.recovery_id ? byId.get(task.ask.recovery_id) : undefined;
    const ask =
      named ??
      oldestFirst.find((candidate) => candidate.ticket_ids.some((ref) => refMatches(ref, task)));
    if (ask) byTask.set(recoveryKey(task), ask);
  }
  return byTask;
}

/** Whether a task is listed under Needs you: asked of the viewer, or stalled. */
function inNeedsYou(task: GlobalTask, recoveries: ReadonlyMap<string, RecoveryAsk>): boolean {
  return task.needs_you || lifecycleWaitsOnUser(task) || recoveries.has(recoveryKey(task));
}

/**
 * How many tasks wait on the answers behind a Needs you row: every listed open task a stall's
 * ask covers, or the task's own question and each sub-task's question waiting on the viewer.
 */
export function tasksHeldUp(
  task: GlobalTask,
  groups: Pick<TaskGroups, "recoveries" | "tasksPerAsk">,
): number {
  const recovery = groups.recoveries.get(recoveryKey(task));
  if (recovery) return groups.tasksPerAsk.get(recovery) ?? 1;
  const waitingSubtasks = task.waiting_on_all ?? (task.waiting_on ? [task.waiting_on] : []);
  const ownQuestion = task.ask_needs_you ?? waitingSubtasks.length === 0;
  return Math.max((ownQuestion ? 1 : 0) + waitingSubtasks.length, 1);
}

/** How many listed open tasks each recovery ask covers. */
function countTasksPerAsk(covered: ReadonlyMap<string, RecoveryAsk>): Map<RecoveryAsk, number> {
  const counts = new Map<RecoveryAsk, number>();
  for (const ask of covered.values()) counts.set(ask, (counts.get(ask) ?? 0) + 1);
  return counts;
}

/** How many rows the Needs you group lists. */
export function needsYouItemCount(tasks: GlobalTask[], asks: readonly RecoveryAsk[] = []): number {
  const recoveries = recoveryAsksByTask(tasks, asks);
  return tasks.filter((task) => inNeedsYou(task, recoveries)).length;
}

/**
 * Needs you always comes first, whatever the grouping: what's asked of you, stalls included.
 * By default the answers that hold up the most tasks lead it.
 * Then in-progress tasks grouped by state, project or agent, each in *sort* order; done
 * tasks fold away at the bottom, most recent first.
 */
export function groupTasks(
  tasks: GlobalTask[],
  groupBy: GroupBy,
  recoveryAsks: readonly RecoveryAsk[] = [],
  sort: TaskSort = DEFAULT_TASK_SORT,
): TaskGroups {
  const recoveries = recoveryAsksByTask(tasks, recoveryAsks);
  const waitsOnYou = (task: GlobalTask) => inNeedsYou(task, recoveries);
  // Counted from every task an ask covers: an agent-wide ask is listed on only one of them.
  const tasksPerAsk = countTasksPerAsk(tasksCoveredByAsks(tasks, recoveryAsks));
  const holds = (task: GlobalTask) => tasksHeldUp(task, { recoveries, tasksPerAsk });
  // The answers that hold up the most tasks lead, but only under the default order: any
  // other sort orders Needs you by its own key.
  const needsYou = tasks
    .filter(waitsOnYou)
    .sort((a, b) => (sort === "default" ? holds(b) - holds(a) : 0) || compareTasks(a, b, sort));
  const rest = tasks.filter((task) => !inNeedsYou(task, recoveries));
  // A done task last moved when it finished, whatever the sort.
  const done = tasks.filter(inDoneSection).sort((a, b) => b.updated_at - a.updated_at);
  const inProgress = rest
    .filter((task) => !isFinished(task))
    .sort((a, b) => compareTasks(a, b, sort));
  if (groupBy === "state") {
    // Work nobody has picked up waits under To do, after what's being worked on.
    const toDo = inProgress.filter(isNotStarted);
    const started = inProgress.filter((task) => !isNotStarted(task));
    const active: ActiveTaskGroup[] = [];
    if (started.length)
      active.push({
        key: "in-progress",
        title: "In progress",
        state: "in-progress",
        kind: "state",
        tasks: started,
      });
    if (toDo.length)
      active.push({ key: "to-do", title: "To do", state: "to-do", kind: "state", tasks: toDo });
    return { recoveries, tasksPerAsk, needsYou, active, done };
  }
  const byKey = new Map<string, ActiveTaskGroup>();
  for (const task of inProgress) {
    const key = groupBy === "project" ? filterValue(task, "project") : filterValue(task, "agent");
    const title =
      groupBy !== "project"
        ? filterLabel(task, "agent")
        : key === NO_PROJECT
          ? NO_PROJECT_GROUP_TITLE
          : filterLabel(task, "project");
    const group = byKey.get(key) ?? {
      key,
      title,
      state: "in-progress" as const,
      kind: groupBy === "project" ? ("project" as const) : ("agent" as const),
      tasks: [],
    };
    group.tasks.push(task);
    byKey.set(key, group);
  }
  return {
    recoveries,
    tasksPerAsk,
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
