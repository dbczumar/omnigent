import { OMNI_AGENT_TASK_CHAT_LABEL } from "@/lib/omniAgentsApi";

/** *rows* without a person's chats about one task: those open from the task, not the sidebar. */
export function withoutTaskChats<T extends { labels?: Record<string, string> | null }>(
  rows: T[],
): T[] {
  return rows.some((row) => row.labels?.[OMNI_AGENT_TASK_CHAT_LABEL])
    ? rows.filter((row) => !row.labels?.[OMNI_AGENT_TASK_CHAT_LABEL])
    : rows;
}
