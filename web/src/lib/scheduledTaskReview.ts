// The typed review an automation change's approval card carries: the `review` the server's
// `_scheduled_task_review_fields` puts on the request, beside the same review as text.

import { describeSchedule } from "@/lib/scheduleText";
import type { ScheduledTask, ScheduledTaskExecutionTarget } from "@/lib/scheduledTasksApi";

/** The policies that ask before an automation change; both write the same review. */
export const SCHEDULED_TASK_REVIEW_POLICIES: ReadonlySet<string> = new Set([
  "__ask_on_scheduled_task_change",
  "__check_scheduled_task_change",
]);

// Keep in sync with SCHEDULED_TASK_REVIEW_KIND in omnigent/policies/builtins/safety.py.
const SCHEDULED_TASK_REVIEW_KIND = "scheduled_task_change";
// The settings that move a reminder off its session's sandbox.
const PLACEMENT_SETTINGS = ["host_id", "workspace", "execution_target", "base_branch"];

export interface ScheduledTaskReview {
  action: "create" | "update";
  /** The task an update changes; null for a create. */
  taskId: string | null;
  /** The lines above the instructions: the request, its permission setting and its settings. */
  summary: string;
  /** `summary` without record IDs or raw schedule rules, for a reader who isn't a developer. */
  displaySummary: string;
  instructions: string;
  /** Whether an update stores `instructions` as the task's prompt, so they diff against it. */
  storedAsIs: boolean;
  /** The saved workflow the change runs, when it names one. */
  workflowId: string | null;
  /** Whether the request sets the permission mode; a legacy update may leave it out. */
  permissionModeSupplied: boolean;
  /** The mode the request sets; null for the agent's default. */
  permissionMode: string | null;
  /** Every argument but the free text, as the request sent it. */
  settings: Readonly<Record<string, unknown>>;
}

/** The review a request's `review` extra carries, or null when it carries none this card reads. */
export function scheduledTaskReviewFromWire(raw: unknown): ScheduledTaskReview | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  const { action, settings } = r;
  if (
    r.kind !== SCHEDULED_TASK_REVIEW_KIND ||
    (action !== "create" && action !== "update") ||
    typeof r.summary !== "string" ||
    typeof r.display_summary !== "string" ||
    typeof r.instructions !== "string" ||
    !settings ||
    typeof settings !== "object" ||
    Array.isArray(settings)
  ) {
    return null;
  }
  const text = (value: unknown) => (typeof value === "string" && value ? value : null);
  return {
    action,
    taskId: action === "update" ? text(r.task_id) : null,
    summary: r.summary,
    displaySummary: r.display_summary,
    instructions: r.instructions,
    storedAsIs: r.stored_as_is === true,
    workflowId: text(r.workflow_id),
    permissionModeSupplied: r.permission_mode_supplied === true,
    permissionMode: text(r.permission_mode),
    settings: settings as Record<string, unknown>,
  };
}

/** One setting an update changes, with its current and requested values as the card shows them. */
export interface ScheduledTaskSettingChange {
  label: string;
  from: string;
  to: string;
}

/** Where a task's runs go: a fresh sandbox, or a connected host, pinned or not. */
export interface ScheduledTaskPlacement {
  executionTarget: ScheduledTaskExecutionTarget;
  hostId: string | null;
}

export interface ComparedSettings {
  changed: ScheduledTaskSettingChange[];
  /** Labels of the compared settings the update leaves as they are. */
  unchanged: string[];
  /** Whether the update gives the task another agent. */
  agentChanges: boolean;
  /** Where the update moves the task's runs, when it moves them. */
  machine: { from: ScheduledTaskPlacement; to: ScheduledTaskPlacement } | null;
}

/**
 * The permission mode, schedule, time zone, agent and machine *review* changes on *task*. A
 * setting the review can't show for certain is left out of both lists.
 */
export function compareScheduledTaskSettings(
  review: ScheduledTaskReview,
  task: ScheduledTask,
): ComparedSettings {
  const changed: ScheduledTaskSettingChange[] = [];
  const unchanged: string[] = [];
  let machine: ComparedSettings["machine"] = null;
  const settings = requestedSettings(review.settings);
  const compare = (label: string, requested: string | undefined, current: string) => {
    if (requested === undefined || requested === current) {
      unchanged.push(label);
      return null;
    }
    const change = { label, from: current, to: requested };
    changed.push(change);
    return change;
  };
  // Left out of an update that changes the agent, the mode's outcome turns on the server.
  if (review.permissionModeSupplied || !settings.has("agent_id")) {
    compare(
      "Permission mode",
      review.permissionModeSupplied ? (review.permissionMode ?? "agent default") : undefined,
      task.permissionMode ?? "agent default",
    );
  }
  // The store keeps the schedule and time zone a request sets to null.
  const [rrule, zone] = ["rrule", "timezone"].map((key) => settings.get(key) ?? undefined);
  // A trigger replaces the schedule in a way the settings can't show as a value.
  if (!settings.has("trigger_config") && task.triggerConfig == null) {
    const schedule = compare("Schedule", rrule, settingText(task.rrule));
    if (schedule) {
      const from = describeSchedule(task.rrule, task.timezone);
      const to = describeSchedule(schedule.to, zone ?? task.timezone);
      // Rules that read the same in words show as they are written.
      if (from !== to) Object.assign(schedule, { from, to });
    }
  }
  compare("Time zone", zone, settingText(task.timezone));
  const agent = compare("Agent", requestedText(settings, "agent_id"), settingText(task.agentId));
  const current = placementOf(task.executionTarget, task.hostId);
  const placement = requestedPlacement(settings, task);
  const next = placement === undefined ? current : placement;
  // The server pins an unpinned task that continues a session to that session's host.
  const sessionHost =
    next?.executionTarget === "connected_host" &&
    next.hostId === null &&
    mayContinueSession(settings, task);
  // A reminder in its session's sandbox leaves it when an update sets where it runs.
  const mayLeaveSessionSandbox =
    task.executionTarget === "managed_sandbox" &&
    task.hostId !== null &&
    PLACEMENT_SETTINGS.some((key) => settings.has(key));
  if (next !== null && !sessionHost) {
    if (next.executionTarget === current.executionTarget && next.hostId === current.hostId) {
      if (!mayLeaveSessionSandbox) unchanged.push("Machine");
    } else {
      machine = { from: current, to: next };
    }
  }
  return { changed, unchanged, agentChanges: agent !== null, machine };
}

/** Each requested setting by key, null for one the request sets to null. */
function requestedSettings(
  settings: Readonly<Record<string, unknown>>,
): Map<string, string | null> {
  const requested = new Map<string, string | null>();
  for (const [key, value] of Object.entries(settings)) {
    requested.set(
      key,
      value === null ? null : typeof value === "string" ? value : JSON.stringify(value),
    );
  }
  return requested;
}

/** A requested setting as the card shows it, "None" for null; undefined when left out. */
function requestedText(settings: Map<string, string | null>, key: string): string | undefined {
  return settings.has(key) ? settingText(settings.get(key) ?? null) : undefined;
}

/** Whether *task* may continue a session once *settings* apply, so it could take that host. */
function mayContinueSession(settings: Map<string, string | null>, task: ScheduledTask): boolean {
  // Any session the update names may be continued.
  if (settings.get("session_id") != null) return true;
  const mode = settings.get("session_mode");
  const continuesMode = mode == null ? task.sessionMode === "continue" : mode !== "new";
  return !settings.has("session_id") && task.sessionId !== null && continuesMode;
}

/**
 * Where *settings* move *task*'s runs: undefined when they leave them where they are, null when
 * the request can't say for certain.
 */
function requestedPlacement(
  settings: Map<string, string | null>,
  task: ScheduledTask,
): ScheduledTaskPlacement | null | undefined {
  if (!settings.has("execution_target") && !settings.has("host_id")) return undefined;
  const target = settings.get("execution_target");
  const host = settings.get("host_id");
  // The server refuses a null host or another target, so neither says where runs would go.
  if (target === null || host === null) return null;
  if (target !== undefined && target !== "connected_host" && target !== "managed_sandbox") {
    return null;
  }
  // A task moved off a sandbox doesn't keep the sandbox's host.
  const keptHost = task.executionTarget === "managed_sandbox" ? null : task.hostId;
  return placementOf(target ?? task.executionTarget, host ?? keptHost);
}

/** A placement as runs see it: a sandbox has no pinned host. */
function placementOf(
  executionTarget: ScheduledTaskExecutionTarget,
  hostId: string | null,
): ScheduledTaskPlacement {
  return { executionTarget, hostId: executionTarget === "managed_sandbox" ? null : hostId };
}

/** A stored value as the card shows it. */
function settingText(value: string | null): string {
  return value ?? "None";
}
