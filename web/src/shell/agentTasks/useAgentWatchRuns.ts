import { useMemo } from "react";
import { useQueries } from "@tanstack/react-query";
import { useFiledAutomations } from "@/projectHome/FactoryProjectAutomations";
import {
  listScheduledTaskRuns,
  type ScheduledTask,
  type ScheduledTaskRun,
} from "@/lib/scheduledTasksApi";
import { watchesOfAgent } from "@/shell/agentTasks/agentActivity";

const NO_RUNS: ScheduledTaskRun[] = [];

/**
 * The watches an agent's board files, each with its recent runs, for the chat's tray and its
 * transcript. A chat that isn't an agent's thread has no board, so it reads nothing.
 */
export function useAgentWatchRuns(boardId: string | null): {
  watches: ScheduledTask[];
  /** Each watch's runs, in the order of `watches`. */
  runsByWatch: ScheduledTaskRun[][];
} {
  const automations = useFiledAutomations(boardId).tasks;
  const watches = useMemo(
    () => (boardId === null ? [] : watchesOfAgent(boardId, automations)),
    [boardId, automations],
  );
  // `combine` keeps the same array while no watch's runs change, so callers can memoize on it.
  const runsByWatch = useQueries({
    queries: watches.map((watch) => ({
      // A check that finished since the last read changes lastCheckedAt, which re-reads the runs.
      queryKey: ["agent-activity-runs", watch.id, watch.lastCheckedAt ?? null],
      queryFn: () => listScheduledTaskRuns(watch.id),
    })),
    combine: (results) => results.map((result) => result.data ?? NO_RUNS),
  });
  return { watches, runsByWatch };
}
