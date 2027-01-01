// Keeps a task list's running workers and their steps current from the session updates
// stream, without polling: the list's worker sessions join the stream's watch-set, and a
// change to one of them re-reads the list.

import { type QueryKey, replaceEqualDeep, useQueryClient } from "@tanstack/react-query";
import { useContext, useEffect, useId, useRef } from "react";

import type { Conversation } from "@/hooks/useConversations";
import { SidebarDataContext } from "@/hooks/useSidebarData";
import { rowSessionState } from "@/hooks/useSessionState";
import type { GlobalTask } from "@/lib/globalTasksApi";
import type { SessionListWireItem } from "@/lib/sessionListCache";
import { sessionUpdatesSocket } from "@/lib/sessionUpdatesSocket";

/** The most worker sessions one list watches, so the sidebar's own rows keep their place. */
export const TASK_WORKERS_WATCHED_MAX = 100;
/**
 * A running worker's row changes with every message it writes, and its step with some of
 * them, so those re-read the list at most this often after its last read.
 */
export const TASK_STEP_REFRESH_MS = 15_000;
/**
 * A start or stop re-reads the list after this long, so a burst of them is one read, and
 * never sooner than {@link TASK_REREAD_MIN_GAP_MS} after the last read.
 */
export const TASK_STATE_COALESCE_MS = 1_000;
export const TASK_REREAD_MIN_GAP_MS = 5_000;

/** The worker sessions of a list's open tasks and their sub-tasks, sorted. */
export function taskWorkerIds(tasks: readonly GlobalTask[] | undefined): string[] {
  const ids = new Set<string>();
  const add = (task: GlobalTask) => {
    if (task.state === "done") return;
    for (const id of task.worker_session_ids ?? []) ids.add(id);
  };
  for (const task of tasks ?? []) {
    add(task);
    for (const sub of task.sub_tasks ?? []) add(sub);
  }
  return [...ids].sort().slice(0, TASK_WORKERS_WATCHED_MAX);
}

/** The worker sessions of the list's tasks it shows running. */
function runningWorkerIds(tasks: readonly GlobalTask[] | undefined): Set<string> {
  const ids = new Set<string>();
  for (const task of tasks ?? []) {
    for (const row of [task, ...(task.sub_tasks ?? [])]) {
      if (row.running) for (const id of row.worker_session_ids ?? []) ids.add(id);
    }
  }
  return ids;
}

// The list counts a session as running only on a live runner, so this does too.
const isRunning = (item: SessionListWireItem) =>
  item.runner_online !== false && rowSessionState(item as Conversation)?.kind === "running";

/** The streamed fields a worker's running state is read from. */
function stateKey(item: SessionListWireItem): string {
  const state = rowSessionState(item as Conversation);
  return JSON.stringify([state?.kind ?? null, item.runner_online ?? null, item.archived ?? null]);
}

/**
 * Re-read the list under *queryKey* when one of its tasks' workers starts, stops or moves on,
 * as the session updates stream reports them.
 */
export function useTaskWorkerUpdates(
  queryKey: QueryKey,
  tasks: readonly GlobalTask[] | undefined,
): void {
  const queryClient = useQueryClient();
  const registerSummarySessions = useContext(SidebarDataContext)?.registerSummarySessions;
  const watchKey = useId();
  const previousIds = useRef<string[]>([]);
  const ids = replaceEqualDeep(previousIds.current, taskWorkerIds(tasks));
  previousIds.current = ids;
  const keyRef = useRef(queryKey);
  keyRef.current = queryKey;
  const listedRunningRef = useRef(new Set<string>());
  listedRunningRef.current = runningWorkerIds(tasks);

  useEffect(() => {
    if (!ids.length) return;
    registerSummarySessions?.(watchKey, ids);
    return () => registerSummarySessions?.(watchKey, null);
  }, [registerSummarySessions, watchKey, ids]);

  useEffect(() => {
    if (!ids.length) return;
    const watched = new Set(ids);
    const seen = new Map<string, { state: string; updatedAt: number | undefined }>();
    let timer: ReturnType<typeof setTimeout> | undefined;
    let dueAt = Infinity;
    let lastRead = 0;
    const reread = () => {
      clearTimeout(timer);
      timer = undefined;
      dueAt = Infinity;
      lastRead = Date.now();
      // Other lists on the same key re-read on the same frame; let them share one fetch.
      void queryClient.invalidateQueries(
        { queryKey: keyRef.current, exact: true },
        { cancelRefetch: false },
      );
    };
    const rereadAfter = (gap: number, wait: number) => {
      const read = queryClient.getQueryState(keyRef.current)?.dataUpdatedAt ?? 0;
      const now = Date.now();
      const at = Math.max(now + wait, Math.max(lastRead, read) + gap);
      if (at >= dueAt) return;
      clearTimeout(timer);
      dueAt = at;
      timer = setTimeout(reread, at - now);
    };
    const unsubscribe = sessionUpdatesSocket.subscribe((frame) => {
      if (frame.type === "removed") {
        if (frame.ids.some((id) => watched.has(id))) {
          rereadAfter(TASK_REREAD_MIN_GAP_MS, TASK_STATE_COALESCE_MS);
        }
        return;
      }
      if (frame.type !== "snapshot" && frame.type !== "changed") return;
      let changed = false;
      let moved = false;
      for (const item of frame.items) {
        if (!watched.has(item.id)) continue;
        const state = stateKey(item);
        const before = seen.get(item.id);
        seen.set(item.id, { state, updatedAt: item.updated_at });
        if (before === undefined) {
          // A worker that started after the list was read isn't running in it yet.
          if (isRunning(item) && !listedRunningRef.current.has(item.id)) changed = true;
        } else if (before.state !== state) changed = true;
        else if (before.updatedAt !== item.updated_at && isRunning(item)) moved = true;
      }
      if (changed) rereadAfter(TASK_REREAD_MIN_GAP_MS, TASK_STATE_COALESCE_MS);
      else if (moved) rereadAfter(TASK_STEP_REFRESH_MS, 0);
    });
    return () => {
      clearTimeout(timer);
      unsubscribe();
    };
  }, [queryClient, ids]);
}
