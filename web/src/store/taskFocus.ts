// Which task each chat is focused on. Focus is per chat and lasts for the browser tab, so a
// reload keeps it and another tab starts unfocused.
import { useSyncExternalStore } from "react";
import type { FocusedTaskRef } from "@/lib/taskFocusHint";
import { markTaskOpened } from "@/store/taskOpened";

export type { FocusedTaskRef } from "@/lib/taskFocusHint";

const STORAGE_PREFIX = "omnigent.taskFocus.";

const focused = new Map<string, FocusedTaskRef | null>();
// Chats whose Tasks panel shows the focused task's detail instead of the list. Not stored:
// a reload comes back to the list, still focused.
const detailShown = new Set<string>();
// The tasks a chat's detail was opened from, most recent last, so back returns to each in turn.
// In memory: a reload, or opening a task from anywhere else, starts back at the list.
const taskTrails = new Map<string, FocusedTaskRef[]>();
const listeners = new Set<() => void>();
// A task to focus the viewer's thread with an agent on once that thread exists: a Tasks page
// click on the agent's task starts a new chat when there's none yet. In memory, and only
// briefly, so a chat started much later, or after a reload, opens unfocused.
const PENDING_AGENT_FOCUS_MS = 10 * 60 * 1000;
const CLOCK_SKEW_ALLOWANCE_MS = 60 * 1000;
const pendingAgentFocus = new Map<string, { task: FocusedTaskRef; at: number }>();

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null;
  }
}

function isFocusedTaskRef(value: unknown): value is FocusedTaskRef {
  if (typeof value !== "object" || value === null) return false;
  const task = value as Record<string, unknown>;
  return (
    typeof task.projectId === "string" &&
    typeof task.ticketId === "string" &&
    typeof task.title === "string" &&
    (task.number === undefined || task.number === null || typeof task.number === "number")
  );
}

function read(conversationId: string): FocusedTaskRef | null {
  if (focused.has(conversationId)) return focused.get(conversationId) ?? null;
  let task: FocusedTaskRef | null;
  try {
    const raw = storage()?.getItem(STORAGE_PREFIX + conversationId);
    const parsed: unknown = raw ? JSON.parse(raw) : null;
    task = isFocusedTaskRef(parsed) ? parsed : null;
  } catch {
    task = null;
  }
  focused.set(conversationId, task);
  return task;
}

function notify() {
  for (const listener of listeners) listener();
}

function write(conversationId: string, task: FocusedTaskRef | null) {
  focused.set(conversationId, task);
  if (!task) {
    detailShown.delete(conversationId);
    taskTrails.delete(conversationId);
  }
  try {
    if (task) storage()?.setItem(STORAGE_PREFIX + conversationId, JSON.stringify(task));
    else storage()?.removeItem(STORAGE_PREFIX + conversationId);
  } catch {
    // Storage full or blocked: focus still holds for this page.
  }
  notify();
}

/** Focus *conversationId*'s chat on *task*, replacing any task it was focused on. */
export function openTask(conversationId: string, task: FocusedTaskRef): void {
  taskTrails.delete(conversationId);
  focusOn(conversationId, task);
}

/** Open *task* in place of the detail showing now, which back then returns to. */
export function openTaskFromTask(conversationId: string, task: FocusedTaskRef): void {
  const current = read(conversationId);
  if (current && current.ticketId !== task.ticketId)
    taskTrails.set(conversationId, [...(taskTrails.get(conversationId) ?? []), current]);
  focusOn(conversationId, task);
}

/** Back from the detail: to the task it was opened from, or else to the task list. */
export function backFromTaskDetail(conversationId: string): void {
  const trail = taskTrails.get(conversationId) ?? [];
  const previous = trail.at(-1);
  if (!previous) {
    hideTaskDetail(conversationId);
    return;
  }
  if (trail.length > 1) taskTrails.set(conversationId, trail.slice(0, -1));
  else taskTrails.delete(conversationId);
  focusOn(conversationId, previous, { force: true });
}

/** The task back returns *conversationId*'s detail to, or null for the task list. */
export function useTaskBackTarget(
  conversationId: string | null | undefined,
): FocusedTaskRef | null {
  return useSyncExternalStore(
    subscribe,
    () => (conversationId ? (taskTrails.get(conversationId)?.at(-1) ?? null) : null),
    () => null,
  );
}

function focusOn(
  conversationId: string,
  task: FocusedTaskRef,
  { force = false }: { force?: boolean } = {},
): void {
  markTaskOpened(task.ticketId);
  const current = read(conversationId);
  if (
    current &&
    current.projectId === task.projectId &&
    current.ticketId === task.ticketId &&
    current.title === task.title &&
    (current.number ?? null) === (task.number ?? null)
  ) {
    if (force) notify();
    return;
  }
  write(conversationId, { ...task });
}

/** End *conversationId*'s task focus. */
export function clearTaskFocus(conversationId: string): void {
  if (read(conversationId) === null) return;
  write(conversationId, null);
}

/** Show the focused task's detail in *conversationId*'s Tasks panel. */
export function showTaskDetail(conversationId: string): void {
  const focusedTask = read(conversationId);
  if (focusedTask === null || detailShown.has(conversationId)) return;
  // Showing a task's detail is opening it, whichever surface asked for it.
  markTaskOpened(focusedTask.ticketId);
  detailShown.add(conversationId);
  notify();
}

/** Back from the task's detail to *conversationId*'s task list; the chat stays focused. */
export function hideTaskDetail(conversationId: string): void {
  taskTrails.delete(conversationId);
  if (!detailShown.delete(conversationId)) return;
  notify();
}

/** Whether *conversationId*'s Tasks panel shows the focused task's detail. */
export function useTaskDetailShown(conversationId: string | null | undefined): boolean {
  return useSyncExternalStore(
    subscribe,
    () =>
      conversationId ? detailShown.has(conversationId) && read(conversationId) !== null : false,
    () => false,
  );
}

/** The task *conversationId*'s chat is focused on, outside React. */
export function getFocusedTask(conversationId: string | null | undefined): FocusedTaskRef | null {
  return conversationId ? read(conversationId) : null;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** The task *conversationId*'s chat is focused on, or null. */
export function useFocusedTask(conversationId: string | null | undefined): FocusedTaskRef | null {
  return useSyncExternalStore(
    subscribe,
    () => getFocusedTask(conversationId),
    () => null,
  );
}

// Chats with a Tasks panel mounted beside them. The panel shows a focused task's detail itself,
// so the tray's dialog stays shut while one is mounted, and the detail shows in one place.
const panelHosts = new Map<string, number>();

/** A Tasks panel beside *conversationId* is mounted; returns the call that unmounts it. */
export function hostTaskDetailInPanel(conversationId: string): () => void {
  panelHosts.set(conversationId, (panelHosts.get(conversationId) ?? 0) + 1);
  notify();
  return () => {
    const hosts = (panelHosts.get(conversationId) ?? 0) - 1;
    if (hosts > 0) panelHosts.set(conversationId, hosts);
    else panelHosts.delete(conversationId);
    notify();
  };
}

/** Whether a Tasks panel beside *conversationId* is mounted and shows the focused task's detail. */
export function useTaskDetailHostedByPanel(conversationId: string | null | undefined): boolean {
  return useSyncExternalStore(
    subscribe,
    () => (conversationId ? (panelHosts.get(conversationId) ?? 0) > 0 : false),
    () => false,
  );
}

/** Forget every chat's focus, for tests. */
export function resetTaskFocusForTesting(): void {
  focused.clear();
  detailShown.clear();
  taskTrails.clear();
  pendingAgentFocus.clear();
  panelHosts.clear();
  try {
    const store = storage();
    if (store) {
      for (const key of Object.keys(store)) {
        if (key.startsWith(STORAGE_PREFIX)) store.removeItem(key);
      }
    }
  } catch {
    // Nothing stored.
  }
  notify();
}

/** Focus the viewer's next thread with *agentId* on *task*, once that thread exists. */
export function focusNextAgentThread(agentId: string, task: FocusedTaskRef): void {
  pendingAgentFocus.set(agentId, { task: { ...task }, at: Date.now() });
  notify();
}

function livePendingAgentTask(agentId: string): FocusedTaskRef | null {
  const pending = pendingAgentFocus.get(agentId);
  if (!pending || Date.now() - pending.at > PENDING_AGENT_FOCUS_MS) return null;
  return pending.task;
}

/**
 * The task the viewer's next thread with *agentId* will open focused on, without taking it: the
 * new-chat page shows it and sends it with the first message.
 */
export function peekNextAgentThreadFocus(agentId: string): FocusedTaskRef | null {
  return livePendingAgentTask(agentId);
}

/** Drop the task the viewer's next thread with *agentId* would open focused on. */
export function clearNextAgentThreadFocus(agentId: string): void {
  if (!pendingAgentFocus.delete(agentId)) return;
  notify();
}

/** The pending task for *agentId*, shown outside React's render cycle. */
export function useNextAgentThreadFocus(agentId: string | null | undefined): FocusedTaskRef | null {
  return useSyncExternalStore(
    subscribe,
    () => (agentId ? livePendingAgentTask(agentId) : null),
    () => null,
  );
}

/**
 * The task a new thread with *agentId* should open focused on, at most once. A thread created
 * before the click isn't the one it started, so it leaves the focus for that one. The
 * allowance covers the server's clock running behind this one.
 */
export function takeNextAgentThreadFocus(
  agentId: string,
  threadCreatedAtMs: number,
): FocusedTaskRef | null {
  const pending = pendingAgentFocus.get(agentId);
  if (!pending) return null;
  if (Date.now() - pending.at > PENDING_AGENT_FOCUS_MS) {
    pendingAgentFocus.delete(agentId);
    notify();
    return null;
  }
  if (threadCreatedAtMs < pending.at - CLOCK_SKEW_ALLOWANCE_MS) return null;
  pendingAgentFocus.delete(agentId);
  notify();
  return pending.task;
}
