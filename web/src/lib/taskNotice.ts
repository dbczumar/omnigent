// The one-time notice an Omni Agent's thread shows on a person's first task: the
// agent's Managers can see every task it works on. The server records it as a
// `resource_event` transcript item and publishes it live; this module reads it back.

/** The `event_type` the server stamps on the notice's transcript item. */
export const TASK_VISIBILITY_NOTICE_EVENT_TYPE = "omni.task.visibility_notice";

/** The `event_type` of the line saying how a task the chat recorded ended. */
export const TASK_OUTCOME_EVENT_TYPE = "omni.task.outcome_notice";

const NOTICE_EVENT_TYPES: readonly unknown[] = [
  TASK_VISIBILITY_NOTICE_EVENT_TYPE,
  TASK_OUTCOME_EVENT_TYPE,
];

/** The notice's text from a persisted or live notice item, or null for any other item. */
export function readTaskNotice(item: Record<string, unknown>): { text: string } | null {
  if (item.type !== "resource_event" || !NOTICE_EVENT_TYPES.includes(item.event_type)) {
    return null;
  }
  const resource = item.resource;
  if (!resource || typeof resource !== "object") return null;
  const text = (resource as Record<string, unknown>).text;
  return typeof text === "string" && text.trim() ? { text } : null;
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
