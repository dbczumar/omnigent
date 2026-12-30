// Re-reads task busy state when the server says a task was filed or moved on a board the
// viewer can read. The Tasks list, tray and sidebar spinners use it, so a task an agent
// starts shows at once rather than on their next poll.

import { useEffect, useRef } from "react";

import { sessionUpdatesSocket } from "@/lib/sessionUpdatesSocket";

/** A burst of filings and moves re-reads once, after this quiet gap. */
export const TASK_FILED_COALESCE_MS = 150;

/** Calls *onFiled* once per burst of `tasks_changed` frames while the component is mounted. */
export function useTaskFiledUpdates(onFiled: () => void): void {
  const latest = useRef(onFiled);
  useEffect(() => {
    latest.current = onFiled;
  });
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const unsubscribe = sessionUpdatesSocket.subscribe((frame) => {
      if (frame.type !== "tasks_changed") return;
      clearTimeout(timer);
      timer = setTimeout(() => {
        timer = undefined;
        latest.current();
      }, TASK_FILED_COALESCE_MS);
    });
    return () => {
      clearTimeout(timer);
      unsubscribe();
    };
  }, []);
}
