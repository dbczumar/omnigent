import { useQueries } from "@tanstack/react-query";
import { CheckIcon, CircleIcon, EyeIcon, ExternalLinkIcon, SquareIcon } from "lucide-react";
import type { ComponentType } from "react";
import { toast } from "sonner";
import { RunningDot } from "@/components/RunningDot";
import { Button } from "@/components/ui/button";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import { useNow } from "@/hooks/useNow";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { useBoardAgent } from "@/shell/agentTasks/useBoardAgent";
import { useAgentTasks } from "@/shell/agentTasks/AgentTasksPanel";
import {
  checkedAgeLabel,
  runningTasksOf,
  startedAgoLabel,
  tasksFiledByWatches,
  watchesOfAgent,
  watchSourceOf,
} from "@/shell/agentTasks/agentActivity";
import { useFiledAutomations } from "@/projectHome/FactoryProjectAutomations";
import { listScheduledTaskRuns, type ScheduledTask } from "@/lib/scheduledTasksApi";
import { getSession, stopSession } from "@/lib/sessionsApi";
import { useNavigate } from "@/lib/routing";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { useOpenedTaskIds } from "@/store/taskOpened";
import { cn } from "@/lib/utils";
import { ComposerChipRow } from "./ChatComposer";

const NO_ROWS: readonly GlobalTask[] = [];

/** The chip classes the composer's local-review chips use. */
const CHIP_CLASS =
  "flex min-w-0 shrink items-center gap-1 rounded-full border border-border bg-muted px-2 py-0.5 text-sm text-muted-foreground";

/**
 * The row above an agent chat's composer: its running tasks, the watches that check a source
 * for it, and the tasks its watches just filed. Nothing shows when none of those exist.
 */
export function AgentActivityTray({ boardId }: { boardId: string }) {
  const navigate = useNavigate();
  const agent = useBoardAgent(boardId);
  // The list the agent's Tasks panel shows: Omni's board is all of its tasks, another agent's is the viewer's.
  const filter = agent?.builtin === "omni" ? "all" : "mine";
  const rows = useAgentTasks(boardId, filter).data?.data ?? NO_ROWS;
  const watches = watchesOfAgent(boardId, useFiledAutomations(boardId).tasks);
  const runs = useQueries({
    queries: watches.map((watch) => ({
      // A check that finished since the last read changes lastCheckedAt, which re-reads the runs.
      queryKey: ["agent-activity-runs", watch.id, watch.lastCheckedAt ?? null],
      queryFn: () => listScheduledTaskRuns(watch.id),
    })),
  });
  const filedIds = tasksFiledByWatches(
    runs.map((query) => query.data ?? []),
    boardId,
  );
  const opened = useOpenedTaskIds();
  const nowMs = useNow().getTime();

  const running = runningTasksOf(rows);
  const runningIds = new Set(running.map((row) => row.id));
  // A filed task leaves the tray once the person opens it; a done one isn't activity any more.
  const filed = rows.filter(
    (row) =>
      row.state !== "done" &&
      !runningIds.has(row.id) &&
      filedIds.has(row.id) &&
      !opened.has(row.id),
  );
  if (running.length === 0 && watches.length === 0 && filed.length === 0) return null;

  const openTask = (row: GlobalTask) => void openGlobalTask(row, navigate);
  return (
    <ComposerChipRow
      className="flex-nowrap justify-end gap-1.5 overflow-hidden whitespace-nowrap"
      data-testid="agent-activity-tray"
    >
      {running.map((row) => (
        <TaskChip
          key={row.id}
          row={row}
          running
          isNew={filedIds.has(row.id) && !opened.has(row.id)}
          onOpen={() => openTask(row)}
        />
      ))}
      {filed.map((row) => (
        <TaskChip key={row.id} row={row} running={false} isNew onOpen={() => openTask(row)} />
      ))}
      {watches.map((watch) => (
        <WatchChip key={watch.id} watch={watch} nowMs={nowMs} />
      ))}
    </ComposerChipRow>
  );
}

function TaskChip({
  row,
  running,
  isNew,
  onOpen,
}: {
  row: GlobalTask;
  running: boolean;
  /** Filed by a watch and not opened in this browser yet. */
  isNew: boolean;
  onOpen: () => void;
}) {
  return (
    <HoverCard openDelay={250} closeDelay={100}>
      <span className={cn(CHIP_CLASS, "max-w-[260px]")}>
        <HoverCardTrigger asChild>
          <button
            type="button"
            className="flex min-w-0 cursor-pointer items-center gap-1 hover:text-foreground"
            onClick={onOpen}
          >
            {running ? (
              <RunningDot className="size-3" />
            ) : (
              <CircleIcon className="size-3 shrink-0" aria-hidden />
            )}
            <span className="truncate">{row.title}</span>
          </button>
        </HoverCardTrigger>
        {isNew && (
          <span
            data-testid="agent-activity-new"
            title="Filed by an automation, not opened yet"
            className="size-1.5 shrink-0 rounded-full bg-primary"
          />
        )}
      </span>
      <HoverCardContent
        className="max-h-64 w-80 max-w-[calc(100vw-2rem)] overflow-y-auto break-words"
        align="start"
      >
        <TaskHoverDetail row={row} running={running} onOpen={onOpen} />
      </HoverCardContent>
    </HoverCard>
  );
}

/** The chip's hover card: the full title, the running step, sub-tasks and the two actions. */
function TaskHoverDetail({
  row,
  running,
  onOpen,
}: {
  row: GlobalTask;
  running: boolean;
  onOpen: () => void;
}) {
  // Only read while the card is open. A running task's start is its running worker's start.
  const workerIds = row.worker_session_ids ?? [];
  const workers = useQueries({
    queries: workerIds.map((id) => ({
      queryKey: ["agent-activity-session", id],
      queryFn: () => getSession(id),
    })),
  });
  const runningWorkers = workers.flatMap((query) =>
    query.data && query.data.status === "running" ? [query.data] : [],
  );
  const startedAt = runningWorkers.length
    ? Math.min(...runningWorkers.map((session) => session.createdAt * 1000))
    : null;
  const nowMs = useNow().getTime();
  const subtasks = row.sub_tasks ?? [];

  const stop = async () => {
    // Read each worker's state at the click, so an idle worker is left alone.
    try {
      const sessions = await Promise.all(workerIds.map((id) => getSession(id)));
      const results = await Promise.allSettled(
        sessions
          .filter((session) => session.status === "running")
          .map((session) => stopSession(session.id)),
      );
      if (results.some((result) => result.status === "rejected")) {
        toast.error("Couldn't stop this task's worker.");
      }
    } catch {
      toast.error("Couldn't stop this task's worker.");
    }
  };

  return (
    <>
      <p className="text-sm font-medium">{row.title}</p>
      {running && (
        <div className="mt-1.5 flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <span className="flex min-w-0 items-center gap-1.5">
            <RunningDot className="size-3" />
            <span className="truncate">{row.step ?? "Running"}</span>
          </span>
          {startedAt !== null && (
            <span className="shrink-0">Started {startedAgoLabel(startedAt, nowMs)}</span>
          )}
        </div>
      )}
      {subtasks.length > 0 && (
        <ul aria-label="Sub-tasks" className="mt-2 flex flex-col gap-1">
          {subtasks.map((sub) => {
            const state = sub.state === "done" ? "done" : sub.running ? "running" : "not-started";
            return (
              <li
                key={sub.id}
                data-testid="agent-activity-subtask"
                data-state={state}
                className="flex items-center gap-1.5 text-xs"
              >
                {state === "done" && <CheckIcon className="size-3 shrink-0" aria-label="Done" />}
                {state === "running" && <RunningDot className="size-3" />}
                {state === "not-started" && (
                  <CircleIcon className="size-3 shrink-0" aria-label="Not started" />
                )}
                <span
                  className={cn(
                    "truncate",
                    state === "done" && "text-muted-foreground line-through",
                  )}
                >
                  {sub.title}
                </span>
              </li>
            );
          })}
        </ul>
      )}
      <div className="mt-2 flex items-center gap-1">
        <Button variant="outline" size="sm" onClick={onOpen}>
          <ExternalLinkIcon />
          Open task
        </Button>
        {running && (
          <Button variant="ghost" size="sm" onClick={() => void stop()}>
            <SquareIcon />
            Stop
          </Button>
        )}
      </div>
    </>
  );
}

function WatchChip({ watch, nowMs }: { watch: ScheduledTask; nowMs: number }) {
  const source = watchSourceOf(watch);
  const Icon: ComponentType<{ className?: string }> = source?.icon ?? EyeIcon;
  // A check in progress shows its spinner, and no age until it finishes.
  const age = watch.checking ? null : checkedAgeLabel(watch.lastCheckedAt, nowMs);
  return (
    <span data-testid="agent-activity-watch" className={cn(CHIP_CLASS, "max-w-[200px]")}>
      {watch.checking ? (
        <RunningDot className="size-3" />
      ) : (
        <Icon className={cn("size-3 shrink-0", source?.iconClassName)} aria-hidden />
      )}
      <span className="truncate">{watch.name}</span>
      {age !== null && <span className="shrink-0 text-xs text-muted-foreground/80">{age}</span>}
    </span>
  );
}
