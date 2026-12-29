import { toast } from "sonner";

import type { GlobalTask } from "@/lib/globalTasksApi";
import { isUrgent } from "@/lib/ticketPriority";

/**
 * Urgent questions are the one exception to "no proactive updates": each one raises a single
 * desktop notice (or an in-app toast where notices aren't allowed) the first time the person
 * it waits on sees it in their Tasks list.
 */
const STORAGE_KEY = "omnigent.urgentNotices.v1";
/** Enough to remember every recent ask without the list growing forever. */
const REMEMBERED_ASKS = 200;

/** One key per question: a re-asked question on the same task is a new notice. */
export function urgentAskKey(task: GlobalTask): string | null {
  if (!task.needs_you || !task.ask || !isUrgent(task.priority)) return null;
  const at = task.ask.position ?? task.ask.raised_at ?? task.ask.question ?? task.ask.reason;
  return `${task.id}:${at}`;
}

function remembered(): string[] {
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "[]");
    return Array.isArray(parsed) ? parsed.filter((key) => typeof key === "string") : [];
  } catch {
    return [];
  }
}

function remember(keys: string[]): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(keys.slice(-REMEMBERED_ASKS)));
  } catch {
    // Storage can be full or disabled; at worst a question notifies again after a reload.
  }
}

/** The Urgent questions in *tasks* not yet noticed, now recorded as noticed. */
export function takeNewUrgentAsks(tasks: readonly GlobalTask[]): GlobalTask[] {
  const seen = remembered();
  const known = new Set(seen);
  const fresh: GlobalTask[] = [];
  for (const task of tasks) {
    const key = urgentAskKey(task);
    if (key === null || known.has(key)) continue;
    known.add(key);
    seen.push(key);
    fresh.push(task);
  }
  if (fresh.length > 0) remember(seen);
  return fresh;
}

function canNotify(): boolean {
  return typeof window !== "undefined" && "Notification" in window;
}

/** Ask for notice permission once, while the person is choosing Urgent. */
export function requestUrgentNoticePermission(): void {
  if (canNotify() && Notification.permission === "default") {
    void Notification.requestPermission().catch(() => undefined);
  }
}

/** Raise one notice for an Urgent task's question. */
export function showUrgentNotice(task: GlobalTask, open: (task: GlobalTask) => void): void {
  const title = `Urgent: ${task.title}`;
  const body = task.ask?.question ?? "An urgent task needs you.";
  if (canNotify() && Notification.permission === "granted") {
    const notice = new Notification(title, { body, tag: `urgent-ask:${task.id}` });
    notice.onclick = () => {
      window.focus();
      open(task);
      notice.close();
    };
    return;
  }
  toast.error(title, {
    description: body,
    action: { label: "Open", onClick: () => open(task) },
  });
}
