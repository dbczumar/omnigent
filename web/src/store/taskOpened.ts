// The tasks this browser has opened, so a task an automation just filed keeps its "new" dot
// until the person opens it. It is per browser, not per account: the server has no record of
// who has looked at a task the automation filed.

import { useSyncExternalStore } from "react";

const STORAGE_KEY = "omnigent:tasks-opened:v1";
/** Enough for every task a person opens for months, while keeping the stored list small. */
const MAX_REMEMBERED = 500;

let opened: ReadonlySet<string> | null = null;
const listeners = new Set<() => void>();

function readOpened(): ReadonlySet<string> {
  if (opened !== null) return opened;
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "[]");
    opened = new Set(
      Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === "string") : [],
    );
  } catch {
    // Storage is unreadable or the value is corrupt: start over rather than fail the tray.
    opened = new Set();
  }
  return opened;
}

function emit(): void {
  for (const listener of listeners) listener();
}

/** Record that this browser has opened the task *ticketId*. */
export function markTaskOpened(ticketId: string): void {
  const current = readOpened();
  if (current.has(ticketId)) return;
  const next = new Set([...current, ticketId].slice(-MAX_REMEMBERED));
  opened = next;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify([...next]));
  } catch {
    // Storage is full or disabled: the task stays marked for this page's life only.
  }
  emit();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // Another tab opening a task should clear the dot here too.
  const onStorage = (event: StorageEvent) => {
    // A null key means the whole storage was cleared, which also forgets every opened task.
    if (event.key !== STORAGE_KEY && event.key !== null) return;
    opened = null;
    emit();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

/** The ids of the tasks this browser has opened; the same set until one is opened. */
export function useOpenedTaskIds(): ReadonlySet<string> {
  return useSyncExternalStore(subscribe, readOpened, readOpened);
}

/** Forget every opened task, for tests. */
export function resetOpenedTasksForTesting(): void {
  opened = null;
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Nothing stored to clear.
  }
  emit();
}
