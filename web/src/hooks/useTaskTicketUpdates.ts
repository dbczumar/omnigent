// Keeps a task list's open tasks current from the Factory ticket stream: a stage move, a
// question or an update on one of them re-reads the list, without waiting for its poll.

import { type QueryKey, replaceEqualDeep, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import type { GlobalTask } from "@/lib/globalTasksApi";
import { type TicketWatchSet, watchTicketSet } from "@/lib/ticketActivityUpdates";

/**
 * The most tickets one list watches. They are background watches, so an open task's own
 * ticket and its sub-tasks take the server's cap first.
 */
export const TASK_TICKETS_WATCHED_MAX = 10;
/** Moves that land together, such as a stage move and its comment, re-read the list once. */
export const TASK_TICKET_COALESCE_MS = 300;

/** The list's unfinished tasks and sub-tasks as `[project, ticket]` pairs, in its order. */
export function openTaskTickets(tasks: readonly GlobalTask[] | undefined): [string, string][] {
  const pairs: [string, string][] = [];
  const seen = new Set<string>();
  const add = (task: GlobalTask) => {
    const id = `${task.project_id}:${task.id}`;
    if (task.state === "done" || seen.has(id)) return;
    seen.add(id);
    pairs.push([task.project_id, task.id]);
  };
  // Top-level tasks first: a sub-task only gets a watch the list has room left for.
  for (const task of tasks ?? []) add(task);
  for (const task of tasks ?? []) for (const sub of task.sub_tasks ?? []) add(sub);
  return pairs.slice(0, TASK_TICKETS_WATCHED_MAX);
}

/** Re-read the list under *queryKey* when one of its open tasks' tickets moves. */
export function useTaskTicketUpdates(
  queryKey: QueryKey,
  tasks: readonly GlobalTask[] | undefined,
): void {
  const queryClient = useQueryClient();
  const previous = useRef<[string, string][]>([]);
  const watched = replaceEqualDeep(previous.current, openTaskTickets(tasks));
  previous.current = watched;
  const keyRef = useRef(queryKey);
  keyRef.current = queryKey;
  const watchedIds = useRef(new Set<string>());
  // Each watched ticket's last position heard. A watch restates it, so only a move past it
  // re-reads; it is kept across watch-set changes, so a restatement after one isn't a move.
  const positions = useRef(new Map<string, number>());
  const handle = useRef<TicketWatchSet | null>(null);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const reread = () => {
      if (timer !== undefined) return;
      timer = setTimeout(() => {
        timer = undefined;
        // Other lists on the same key hear the same frame; let them share one fetch.
        void queryClient.invalidateQueries(
          { queryKey: keyRef.current, exact: true },
          { cancelRefetch: false },
        );
      }, TASK_TICKET_COALESCE_MS);
    };
    const watch = watchTicketSet(
      (frame) => {
        if (frame.type !== "ticket_activity" && frame.type !== "ticket_removed") return;
        const id = `${frame.project_id}:${frame.ticket_id}`;
        if (!watchedIds.current.has(id)) return;
        if (frame.type === "ticket_removed") {
          positions.current.delete(id);
          reread();
          return;
        }
        const before = positions.current.get(id);
        positions.current.set(id, frame.position);
        if (before !== undefined && frame.position > before) reread();
      },
      { background: true },
    );
    handle.current = watch;
    return () => {
      // A re-read already due still runs: the list it refreshes may outlive this hook.
      if (timer !== undefined) {
        clearTimeout(timer);
        void queryClient.invalidateQueries(
          { queryKey: keyRef.current, exact: true },
          { cancelRefetch: false },
        );
      }
      handle.current = null;
      watch.stop();
    };
  }, [queryClient]);

  useEffect(() => {
    const ids = new Set(watched.map(([project, ticket]) => `${project}:${ticket}`));
    watchedIds.current = ids;
    for (const id of positions.current.keys()) if (!ids.has(id)) positions.current.delete(id);
    handle.current?.set(watched.map(([project_id, ticket_id]) => ({ project_id, ticket_id })));
  }, [watched, queryClient]);
}
