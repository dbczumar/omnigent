import type { GlobalTask, GlobalTaskSource } from "@/lib/globalTasksApi";

/**
 * The structured source a task row and the Source filter show.
 * v2 relies strictly on the server-supplied typed `source` field rather than
 * parsing free-text label strings.
 */
export function rowSourceOf(task: GlobalTask): GlobalTaskSource | null {
  return task.source ?? null;
}
