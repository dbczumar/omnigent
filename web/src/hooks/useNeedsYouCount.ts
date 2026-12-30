import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";

import {
  type GlobalTask,
  type GlobalTaskList,
  globalTaskKeys,
  listTasks,
  TASKS_DONE_DAYS,
} from "@/lib/globalTasksApi";
import { useTaskWorkerUpdates } from "@/hooks/useTaskWorkerUpdates";
import { useNavigate } from "@/lib/routing";
import { needsYouItemCount } from "@/pages/globalTasks/taskGrouping";
import { isUrgent } from "@/lib/ticketPriority";
import { showUrgentNotice, takeNewUrgentAsks } from "@/lib/urgentNotices";

const NEEDS_YOU_REFETCH_MS = 30_000;
/** While Urgent work is moving, its question should reach the person in seconds. */
export const URGENT_REFETCH_MS = 5_000;
/** Urgent work idle this long has gone quiet, so the list goes back to its usual pace. */
const URGENT_ACTIVE_SECONDS = 30 * 60;

function hasActiveUrgent(tasks: readonly GlobalTask[] | undefined): boolean {
  const since = Date.now() / 1000 - URGENT_ACTIVE_SECONDS;
  return (tasks ?? []).some(
    (task) => task.state !== "done" && isUrgent(task.priority) && task.updated_at >= since,
  );
}

/** The viewer's default Tasks list, read faster while any of its Urgent work is moving. */
function useMyTaskList(enabled: boolean): GlobalTaskList | undefined {
  const query = useQuery({
    // The Tasks page's own query, so the two share one read.
    queryKey: globalTaskKeys.list("mine", TASKS_DONE_DAYS),
    queryFn: ({ signal }) => listTasks({ show: "mine", doneDays: TASKS_DONE_DAYS }, signal),
    refetchInterval: (current) =>
      hasActiveUrgent(current.state.data?.data) ? URGENT_REFETCH_MS : NEEDS_YOU_REFETCH_MS,
    enabled,
  });
  useTaskWorkerUpdates(
    globalTaskKeys.list("mine", TASKS_DONE_DAYS),
    enabled ? query.data?.data : undefined,
  );
  return enabled ? query.data : undefined;
}

function useMyTasks(enabled: boolean): GlobalTask[] | undefined {
  return useMyTaskList(enabled)?.data;
}

/**
 * How many tasks wait on the viewer, as the Tasks page's "Needs you" group counts them.
 *
 * Reads the page's default list under the same key, so the nav and the page share one
 * request and an answered ask (which invalidates every Tasks list) updates both.
 * Every ask the viewer answers is in "mine", so the default list holds them all. A task
 * stalled for a cause is its own row, so each one counts.
 */
export function useNeedsYouCount(enabled: boolean): number {
  const list = useMyTaskList(enabled);
  return list ? needsYouItemCount(list.data, list.recovery_asks) : 0;
}

/** One immediate notice for each Urgent question waiting on the viewer, from the same list. */
export function useUrgentNotices(enabled: boolean): void {
  const navigate = useNavigate();
  const tasks = useMyTasks(enabled);
  useEffect(() => {
    if (!tasks) return;
    for (const task of takeNewUrgentAsks(tasks)) {
      showUrgentNotice(task, (opened) => {
        navigate(
          opened.number != null ? `/projects/${opened.project_id}/T-${opened.number}` : "/inbox",
        );
      });
    }
  }, [tasks, navigate]);
}
