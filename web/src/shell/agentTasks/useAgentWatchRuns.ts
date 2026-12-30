import { useMemo } from "react";
import { keepPreviousData, useQueries, type UseQueryResult } from "@tanstack/react-query";
import { useFiledAutomations } from "@/projectHome/FactoryProjectAutomations";
import {
  listScheduledTaskRuns,
  listScheduledTaskRunsPage,
  type ScheduledTask,
  type ScheduledTaskRun,
} from "@/lib/scheduledTasksApi";
import {
  watchCheckedAt,
  watchesOfAgent,
  watchFiledTasksOf,
  type WatchFiledTask,
} from "@/shell/agentTasks/agentActivity";

const NO_RUNS: ScheduledTaskRun[] = [];

/** Runs per page the transcript reads, and the most pages it reads for one watch. */
export const FILED_RUN_PAGE_SIZE = 100;
export const FILED_RUN_MAX_PAGES = 3;

function runsOf(results: readonly UseQueryResult<ScheduledTaskRun[]>[]): ScheduledTaskRun[][] {
  return results.map((result) => result.data ?? NO_RUNS);
}

/** The watches an agent's board files. Memoized so the queries built from them stay stable. */
function useAgentWatches(boardId: string | null): ScheduledTask[] {
  const automations = useFiledAutomations(boardId).tasks;
  return useMemo(
    () => (boardId === null ? [] : watchesOfAgent(boardId, automations)),
    [boardId, automations],
  );
}

/**
 * The watches an agent's board files, each with its recent runs, for the chat's tray. A chat
 * that isn't an agent's thread has no board, so it reads nothing.
 */
export function useAgentWatchRuns(boardId: string | null): {
  watches: ScheduledTask[];
  /** Each watch's runs, in the order of `watches`. */
  runsByWatch: ScheduledTaskRun[][];
} {
  const watches = useAgentWatches(boardId);
  // `combine` keeps the same array while no watch's runs change, so callers can memoize on it.
  const runsByWatch = useQueries({
    queries: watches.map((watch) => ({
      // A check that finished since the last read changes when it was last checked, or a
      // scheduled run's status, which re-reads the runs.
      queryKey: [
        "agent-activity-runs",
        watch.id,
        watchCheckedAt(watch),
        watch.lastRunStatus ?? null,
      ],
      queryFn: () => listScheduledTaskRuns(watch.id),
    })),
    combine: runsOf,
  });
  return { watches, runsByWatch };
}

/**
 * Reads a watch's runs newest first, page by page, until a page reaches `sinceS` or the pages
 * run out. With no `sinceS` only the first page is read.
 */
export async function readWatchRunsSince(
  readPage: (
    after: string | null,
  ) => Promise<{ runs: ScheduledTaskRun[]; nextCursor: string | null }>,
  sinceS: number | null,
  maxPages: number = FILED_RUN_MAX_PAGES,
): Promise<ScheduledTaskRun[]> {
  const runs: ScheduledTaskRun[] = [];
  let after: string | null = null;
  for (let page = 0; page < maxPages; page++) {
    // oxlint-disable-next-line no-await-in-loop -- Each page needs the cursor the last one returned.
    const result = await readPage(after);
    runs.push(...result.runs);
    const oldest = result.runs[result.runs.length - 1];
    if (
      result.nextCursor === null ||
      sinceS === null ||
      oldest === undefined ||
      oldest.scheduledAt <= sinceS
    ) {
      break;
    }
    after = result.nextCursor;
  }
  return runs;
}

/**
 * The tasks an agent's watches filed, for the agent's transcript. Reads further back than the
 * tray's first page so a task filed before the newest runs still gets its line, as far back as
 * `sinceS`, the oldest time the transcript has loaded, and at most a few pages.
 */
export function useAgentFiledTasks(
  boardId: string | null,
  sinceS: number | null,
): WatchFiledTask[] {
  const watches = useAgentWatches(boardId);
  const runsByWatch = useQueries({
    queries: watches.map((watch) => ({
      queryKey: [
        "agent-filed-runs",
        watch.id,
        watchCheckedAt(watch),
        watch.lastRunStatus ?? null,
        sinceS,
      ],
      queryFn: () =>
        readWatchRunsSince(
          (after) => listScheduledTaskRunsPage(watch.id, { after, limit: FILED_RUN_PAGE_SIZE }),
          sinceS,
        ),
      // Loading older history or a new watch check changes the key; keep the lines meanwhile.
      placeholderData: keepPreviousData,
    })),
    combine: runsOf,
  });
  return useMemo(() => watchFiledTasksOf(watches, runsByWatch), [watches, runsByWatch]);
}
