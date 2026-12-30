import { useEffect, useMemo, useRef } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { getTaskSubtasks, type Subtask, taskSubtaskKeys } from "@/lib/globalTasksApi";
import {
  factoryUpdatesRoutedProject,
  type TicketWatchSet,
  watchTicketSet,
} from "@/lib/ticketActivityUpdates";
import { factoryUpdatesSocket } from "@/lib/sessionUpdatesSocket";

/**
 * The most sub-tasks an open ticket watches: the unfinished ones, in the task's order. With
 * its own ticket, they come ahead of any list's watches under the socket's cap.
 */
export const WATCHED_SUBTASK_LIMIT = 8;
/** Sub-task pushes that land together, such as a stage move and its comment, refresh once. */
export const SUBTASK_REFRESH_DELAY_MS = 100;
/**
 * A board page's connection hears only that board's tickets, so sub-tasks on other boards
 * are re-read this often there instead.
 */
export const OFF_ROUTE_SUBTASK_POLL_MS = 10_000;
/**
 * Pushes need the tab's updates socket. While it's down (reconnecting, or blocked by a proxy)
 * sub-tasks are re-read this often, the activity list's own fallback cadence.
 */
export const SOCKET_DOWN_SUBTASK_POLL_MS = 5_000;

const FINISHED: ReadonlySet<Subtask["status"]> = new Set(["done", "dropped", null]);

/**
 * Keeps an open ticket's sub-tasks current from the event stream.
 *
 * Its own events (*lastPosition*) can add, drop or reorder sub-tasks. A sub-task's stage
 * moves on its own board, often another project's, so each sub-task's ticket is watched
 * too. Files and pull requests refresh from the ticket's output events elsewhere.
 */
export function useTicketDetailLive(
  projectId: string,
  ticketId: string,
  lastPosition: number | undefined,
  enabled: boolean,
): void {
  const client = useQueryClient();
  const subtasksKey = useMemo(
    () => taskSubtaskKeys.task(projectId, ticketId),
    [projectId, ticketId],
  );
  const seen = useRef<{ key: string; position: number } | null>(null);
  useEffect(() => {
    if (!enabled || lastPosition === undefined) return;
    const key = `${projectId}:${ticketId}`;
    const previous = seen.current;
    seen.current = { key, position: lastPosition };
    if (previous?.key === key && lastPosition > previous.position)
      void client.invalidateQueries({ queryKey: subtasksKey, exact: true });
  }, [client, enabled, lastPosition, projectId, ticketId, subtasksKey]);

  // Reads the Sub-tasks section's list without fetching it for a ticket that shows none.
  const subtasks = useQuery({
    queryKey: subtasksKey,
    queryFn: ({ signal }) => getTaskSubtasks(projectId, ticketId, signal),
    enabled: false,
  });
  const watchedKey = useMemo(() => {
    const rows = (subtasks.data?.data ?? []).filter(
      (row) => !row.hidden && !(row.project_id === projectId && row.ticket_id === ticketId),
    );
    const ordered = [
      ...rows.filter((row) => !FINISHED.has(row.status)),
      ...rows.filter((row) => FINISHED.has(row.status)),
    ];
    return JSON.stringify(
      ordered.slice(0, WATCHED_SUBTASK_LIMIT).map((row) => [row.project_id, row.ticket_id]),
    );
  }, [subtasks.data, projectId, ticketId]);

  const watchedIds = useRef(new Set<string>());
  // A watch restates each position, so only a move past the last one heard refreshes; kept
  // across watch-set changes, so a restatement after one isn't a move.
  const positions = useRef(new Map<string, number>());
  const handle = useRef<TicketWatchSet | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const refresh = () => {
      if (timer !== undefined) return;
      timer = setTimeout(() => {
        timer = undefined;
        void client.invalidateQueries({ queryKey: subtasksKey, exact: true });
      }, SUBTASK_REFRESH_DELAY_MS);
    };
    const watch = watchTicketSet((frame) => {
      if (frame.type !== "ticket_activity" && frame.type !== "ticket_removed") return;
      const id = `${frame.project_id}:${frame.ticket_id}`;
      if (!watchedIds.current.has(id)) return;
      if (frame.type === "ticket_removed") {
        positions.current.delete(id);
        refresh();
        return;
      }
      const before = positions.current.get(id);
      positions.current.set(id, frame.position);
      if (before !== undefined && frame.position > before) refresh();
    });
    handle.current = watch;
    positions.current = new Map();
    return () => {
      clearTimeout(timer);
      handle.current = null;
      watch.stop();
    };
  }, [client, enabled, subtasksKey]);

  useEffect(() => {
    if (!enabled) return;
    const poll = setInterval(() => {
      if (document.visibilityState !== "hidden" && !factoryUpdatesSocket.isConnected())
        void client.invalidateQueries({ queryKey: subtasksKey, exact: true });
    }, SOCKET_DOWN_SUBTASK_POLL_MS);
    return () => clearInterval(poll);
  }, [client, enabled, subtasksKey]);

  useEffect(() => {
    const all = JSON.parse(watchedKey) as [string, string][];
    const route = factoryUpdatesRoutedProject();
    const heard = all.filter(([project]) => route === null || project === route);
    const ids = new Set(heard.map(([project, ticket]) => `${project}:${ticket}`));
    watchedIds.current = ids;
    for (const id of positions.current.keys()) if (!ids.has(id)) positions.current.delete(id);
    handle.current?.set(heard.map(([project_id, ticket_id]) => ({ project_id, ticket_id })));
    if (!enabled || heard.length === all.length) return;
    const poll = setInterval(() => {
      // While the socket is down the faster poll above covers every sub-task.
      if (document.visibilityState !== "hidden" && factoryUpdatesSocket.isConnected())
        void client.invalidateQueries({ queryKey: subtasksKey, exact: true });
    }, OFF_ROUTE_SUBTASK_POLL_MS);
    return () => clearInterval(poll);
  }, [client, enabled, subtasksKey, watchedKey]);
}
