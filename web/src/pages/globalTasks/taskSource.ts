import type { GlobalTask } from "@/lib/globalTasksApi";

/** Why a task started, and the item it came from, as the task's labels record them. */
export interface TaskSource {
  /** The automation or event that started the work, e.g. "via Slack · Watch channel". */
  trigger: string | null;
  /** A web link to the item, when the automation recorded one. */
  url: string | null;
}

const SOURCE_LABEL_KEY = "source";
const SOURCE_LINK_LABEL_KEY = "source_link";

/** The trigger and source link a task row shows, or `null` when the task records neither. */
export function taskSource(task: GlobalTask): TaskSource | null {
  const labels = task.labels ?? [];
  const value = (key: string) => labels.find((label) => label.key === key)?.value?.trim() || null;
  const trigger = value(SOURCE_LABEL_KEY);
  const link = value(SOURCE_LINK_LABEL_KEY);
  // Only web links open from a row; any other scheme stays text, never a clickable link.
  const url = link !== null && /^https?:\/\//i.test(link) ? link : null;
  if (trigger === null && url === null) return null;
  return { trigger, url };
}
