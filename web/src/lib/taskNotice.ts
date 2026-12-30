// The one-time notice an Omni Agent's thread shows on a person's first task: the
// agent's Managers can see every task it works on. The server records it as a
// `resource_event` transcript item and publishes it live; this module reads it back.

/** The `event_type` the server stamps on the notice's transcript item. */
export const TASK_VISIBILITY_NOTICE_EVENT_TYPE = "omni.task.visibility_notice";

/** The `event_type` of the line saying how a task the chat recorded ended. */
export const TASK_OUTCOME_EVENT_TYPE = "omni.task.outcome_notice";

/** The `event_type` of the notice that an automation stopped on the model's budget. */
export const BUDGET_STOP_NOTICE_EVENT_TYPE = "omni.agent.budget_stop_notice";

const NOTICE_EVENT_TYPES: readonly unknown[] = [
  TASK_VISIBILITY_NOTICE_EVENT_TYPE,
  TASK_OUTCOME_EVENT_TYPE,
  BUDGET_STOP_NOTICE_EVENT_TYPE,
];

/** A notice's text and, for a task's outcome line, how it ended and which task it names. */
export interface TaskNoticeFields {
  text: string;
  outcome?: string;
  ticketId?: string;
  /** The task's full result, in markdown, when the line shows only its first part. */
  detail?: string;
}

/** The notice's fields from a persisted or live notice item, or null for any other item. */
export function readTaskNotice(item: Record<string, unknown>): TaskNoticeFields | null {
  if (item.type !== "resource_event" || !NOTICE_EVENT_TYPES.includes(item.event_type)) {
    return null;
  }
  const resource = item.resource;
  if (!resource || typeof resource !== "object") return null;
  const { text, outcome, detail } = resource as Record<string, unknown>;
  if (typeof text !== "string" || !text.trim()) return null;
  const notice: TaskNoticeFields = { text };
  // Only an outcome line names a task whose later line can settle it.
  if (typeof outcome === "string") {
    notice.outcome = outcome;
    if (item.resource_type === "ticket" && typeof item.resource_id === "string") {
      notice.ticketId = item.resource_id;
    }
    if (typeof detail === "string" && detail.trim()) notice.detail = detail;
  }
  return notice;
}

/** What a stuck line reads once the same task's paused line follows it. */
export const STUCK_PAUSED_RESOLUTION = "No longer stuck: paused by the spend limit.";

interface ResolvableNotice {
  kind: string;
  outcome?: string;
  ticketId?: string;
  resolved?: string;
}

/**
 * Mark each stuck line that a later paused line for the same task answers. The stuck
 * flag comes off when the limit is found to hold the task, so its line stays in place but
 * reads resolved. Returns the same array when nothing changes; changed entries are copies.
 */
export function resolveStuckNotices<T extends ResolvableNotice>(entries: T[]): T[] {
  const pausedLater = new Set<string>();
  let out: T[] | null = null;
  for (let i = entries.length - 1; i >= 0; i -= 1) {
    const entry = entries[i]!;
    if (entry.kind !== "task_notice" || !entry.ticketId) continue;
    if (entry.outcome === "paused") pausedLater.add(entry.ticketId);
    const resolved =
      entry.outcome === "stuck" && pausedLater.has(entry.ticketId)
        ? STUCK_PAUSED_RESOLUTION
        : undefined;
    // A paused line settles only the stuck line just before it, not one from an earlier flag.
    if (entry.outcome === "stuck") pausedLater.delete(entry.ticketId);
    if (entry.resolved === resolved) continue;
    out ??= entries.slice();
    out[i] = { ...entry, resolved };
  }
  return out ?? entries;
}

/**
 * A notice's text as plain runs and task references (`T-12`), so each reference can
 * link. `at` is the reference's offset in the text, which keys it even when a task is
 * named twice.
 */
export function splitTaskReferences(text: string): (string | { reference: string; at: number })[] {
  const parts: (string | { reference: string; at: number })[] = [];
  let at = 0;
  text.split(/\b(T-[1-9][0-9]{0,14})\b/).forEach((part, index) => {
    if (part !== "") parts.push(index % 2 === 1 ? { reference: part, at } : part);
    at += part.length;
  });
  return parts;
}
