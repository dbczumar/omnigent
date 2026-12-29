// The one-time notice an Omni Agent's thread shows on a person's first task: the
// agent's Managers can see every task on its board. The server records it as a
// `resource_event` transcript item and publishes it live; this module reads it back.

/** The `event_type` the server stamps on the notice's transcript item. */
export const TASK_VISIBILITY_NOTICE_EVENT_TYPE = "omni.task.visibility_notice";

/** The notice's text from a persisted or live notice item, or null for any other item. */
export function readTaskNotice(item: Record<string, unknown>): { text: string } | null {
  if (item.type !== "resource_event" || item.event_type !== TASK_VISIBILITY_NOTICE_EVENT_TYPE) {
    return null;
  }
  const resource = item.resource;
  if (!resource || typeof resource !== "object") return null;
  const text = (resource as Record<string, unknown>).text;
  return typeof text === "string" && text.trim() ? { text } : null;
}
