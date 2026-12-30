import { useQueries, useQueryClient } from "@tanstack/react-query";
import { CheckIcon, CircleIcon, EyeIcon, ExternalLinkIcon, SquareIcon } from "lucide-react";
import type { ComponentType } from "react";
import { toast } from "sonner";
import { RunningDot } from "@/components/RunningDot";
import { Button } from "@/components/ui/button";
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card";
import { useNow } from "@/hooks/useNow";
import { globalTaskKeys, type GlobalTask } from "@/lib/globalTasksApi";
import { useBoardAgent } from "@/shell/agentTasks/useBoardAgent";
import { useAgentTasks } from "@/shell/agentTasks/AgentTasksPanel";
import {
  checkedAgeLabel,
  runningTasksOf,
  runningWorkStartedAt,
  startedAgoLabel,
  tasksFiledByWatches,
  TRAY_CHIP_LIMIT,
  watchesOfAgent,
  watchSourceLabel,
  watchAccessibleName,
  watchSourceOf,
  workerSessionIds,
  workerSessionsOf,
  workersToStop,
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

/**
 * Styled like the composer's local-review chips. Task chips share the row and truncate their
 * titles down to a readable minimum.
 */
const CHIP_CLASS =
  "flex min-w-[4.5rem] shrink items-center justify-center gap-1 rounded-full border border-border bg-muted px-2 py-0.5 text-sm text-muted-foreground max-w-[220px]";

/** A source chip is display only. Its label truncates when the row is too narrow for it. */
const WATCH_CHIP_CLASS =
  "flex min-w-0 shrink items-center gap-1 whitespace-nowrap rounded-full border border-border bg-muted px-2 py-0.5 text-sm text-muted-foreground";

/**
 * A task button's tap target on a phone: a 44px box centred on the pill's middle, across the
 * button's width, and at least 44px wide itself. The tray row is 44px tall on a phone too
 * (TRAY_ROW_CLASS), so the box stays inside the tray and clear of the queued messages, the other
 * trays and the composer. The -22px margin centres the box whatever the pill's height.
 */
const TOUCH_TARGET_CLASS =
  "max-md:relative max-md:min-w-11 max-md:after:absolute max-md:after:inset-x-0 max-md:after:top-1/2 max-md:after:-mt-[22px] max-md:after:h-11 max-md:after:content-['']";

/**
 * On a phone the row is a 44px box with its chips centred, so every tap target fits inside it.
 * Its top margin is cleared, because the composer's -mt-1 would pull the tray into the element
 * above it.
 */
const TRAY_ROW_CLASS = "max-md:min-h-11 max-md:mt-0 max-md:items-center max-md:py-0";

/**
 * The row above an agent chat's composer: its running tasks, the watches that check a source
 * for it, and the tasks its watches just filed. Nothing shows when none of those exist.
 * `conversationId` is the chat the row sits in, which a task opened from it continues.
 */
export function AgentActivityTray({
  boardId,
  conversationId,
}: {
  boardId: string;
  conversationId: string | null;
}) {
  const navigate = useNavigate();
  const agent = useBoardAgent(boardId);
  // The list the agent's Tasks panel shows: Omni's board is all of its tasks, another agent's is the viewer's.
  const filter = agent?.builtin === "omni" ? "all" : "mine";
  const tasks = useAgentTasks(boardId, filter);
  const rows = tasks.data?.data ?? NO_ROWS;
  // The task as the list reads it now, or null when that read fails or no longer lists it.
  const refreshRow = async (id: string): Promise<GlobalTask | null> => {
    const result = await tasks.refetch();
    if (result.isError) return null;
    return result.data?.data.find((row) => row.id === id) ?? null;
  };
  const watches = watchesOfAgent(boardId, useFiledAutomations(boardId).tasks);
  const runs = useQueries({
    queries: watches.map((watch) => ({
      // A check that finished since the last read changes lastCheckedAt, which re-reads the runs.
      queryKey: ["agent-activity-runs", watch.id, watch.lastCheckedAt ?? null],
      queryFn: () => listScheduledTaskRuns(watch.id),
    })),
  });
  const nowMs = useNow().getTime();
  const filedIds = tasksFiledByWatches(
    runs.map((query) => query.data ?? []),
    boardId,
    nowMs,
  );
  const opened = useOpenedTaskIds();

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

  // Running chips win the room, then watches, then just-filed tasks.
  const shownRunning = running.slice(0, TRAY_CHIP_LIMIT);
  const shownWatches = watches.slice(0, TRAY_CHIP_LIMIT - shownRunning.length);
  const shownFiled = filed.slice(0, TRAY_CHIP_LIMIT - shownRunning.length - shownWatches.length);

  const openTask = (row: GlobalTask) => void openGlobalTask(row, navigate, conversationId);
  // Task chips sit on the left and clip at their own edge; source chips sit on the right and
  // truncate their labels when the row is narrow.
  return (
    <ComposerChipRow
      className={cn(
        "flex-nowrap justify-between gap-1.5 overflow-x-clip overflow-y-visible whitespace-nowrap",
        TRAY_ROW_CLASS,
      )}
      data-testid="agent-activity-tray"
    >
      {/* With a task to show, the tasks keep at least one chip's width, so the source chips shrink
          before a task is hidden. */}
      <div
        className={cn(
          "flex flex-1 items-center gap-1.5 overflow-x-clip overflow-y-visible",
          shownRunning.length + shownFiled.length > 0 ? "min-w-[4.5rem]" : "min-w-0",
        )}
        data-testid="agent-activity-tasks"
      >
        {shownRunning.map((row) => (
          <TaskChip
            key={row.id}
            row={row}
            running
            isNew={filedIds.has(row.id) && !opened.has(row.id)}
            conversationId={conversationId}
            onOpen={() => openTask(row)}
            refreshRow={refreshRow}
          />
        ))}
        {shownFiled.map((row) => (
          <TaskChip
            key={row.id}
            row={row}
            running={false}
            isNew
            conversationId={conversationId}
            onOpen={() => openTask(row)}
            refreshRow={refreshRow}
          />
        ))}
      </div>
      {shownWatches.length > 0 && (
        <div
          className="flex min-w-0 shrink items-center gap-1.5"
          data-testid="agent-activity-sources"
        >
          {shownWatches.map((watch) => (
            <WatchChip key={watch.id} watch={watch} nowMs={nowMs} />
          ))}
        </div>
      )}
    </ComposerChipRow>
  );
}

function TaskChip({
  row,
  running,
  isNew,
  conversationId,
  onOpen,
  refreshRow,
}: {
  row: GlobalTask;
  running: boolean;
  /** Filed by a watch and not opened in this browser yet. */
  isNew: boolean;
  conversationId: string | null;
  onOpen: () => void;
  refreshRow: (id: string) => Promise<GlobalTask | null>;
}) {
  return (
    <HoverCard openDelay={250} closeDelay={100}>
      <span className={CHIP_CLASS}>
        <HoverCardTrigger asChild>
          <button
            type="button"
            data-hit-kind={running ? "running" : "filed"}
            className={cn(
              "flex min-w-0 cursor-pointer items-center gap-1 hover:text-foreground",
              TOUCH_TARGET_CLASS,
            )}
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
        <TaskHoverDetail
          row={row}
          running={running}
          conversationId={conversationId}
          onOpen={onOpen}
          refreshRow={refreshRow}
        />
      </HoverCardContent>
    </HoverCard>
  );
}

/** The chip's hover card: the full title, the running step, sub-tasks and the two actions. */
function TaskHoverDetail({
  row,
  running,
  conversationId,
  onOpen,
  refreshRow,
}: {
  row: GlobalTask;
  running: boolean;
  conversationId: string | null;
  onOpen: () => void;
  /** The task as the list reads it now, or null when it can't say. */
  refreshRow: (id: string) => Promise<GlobalTask | null>;
}) {
  const queryClient = useQueryClient();
  // Only read while the card is open: the sessions of the task and its running sub-tasks. A
  // running task's start is that of its earliest working session. Each is read anew when the
  // card opens, so an earlier read doesn't show a start that has since changed.
  const workerRefs = workerSessionsOf(row);
  const sessionIds = workerSessionIds(workerRefs);
  const workers = useQueries({
    queries: sessionIds.map((sessionId) => ({
      queryKey: ["agent-activity-session", sessionId],
      queryFn: () => getSession(sessionId),
      staleTime: 0,
      refetchOnMount: "always" as const,
    })),
  });
  const startedAt = runningWorkStartedAt(
    workerRefs,
    new Map(
      sessionIds.map((sessionId, index) => {
        const query = workers[index];
        return [sessionId, query.isFetchedAfterMount && !query.isError ? query.data : undefined];
      }),
    ),
  );
  const nowMs = useNow().getTime();
  const subtasks = row.sub_tasks ?? [];

  const stop = async () => {
    // The task and its running sub-tasks as the list reads them now, so a task that has since
    // stopped isn't stopped from an old read. When the list can't say, only sessions that read
    // as working are stopped, never an idle worker it was reported running through.
    const fresh = await refreshRow(row.id);
    const refs = fresh ? workerSessionsOf(fresh) : workerRefs;
    const ids = workerSessionIds(refs);
    // Every session of those, read now: only a session doing a running task's work, its turn or
    // background work after one, and that the server labels as that task's worker, is stopped.
    // Stopping it ends its background work too. The current chat is left alone even when it is
    // linked to the task.
    const reads = await Promise.allSettled(ids.map((sessionId) => getSession(sessionId)));
    const failed = reads.some((read) => read.status === "rejected");
    const toStop = workersToStop(
      refs,
      new Map(
        ids.map((sessionId, index) => {
          const read = reads[index];
          return [sessionId, read.status === "fulfilled" ? read.value : undefined];
        }),
      ),
      { fallback: fresh !== null },
    ).filter((sessionId) => sessionId !== conversationId);
    if (toStop.length === 0) {
      toast.error(
        failed
          ? "Couldn't stop this task's worker."
          : "Nothing to stop: this task's work isn't running in a worker.",
      );
      return;
    }
    const stops = await Promise.allSettled(toStop.map((sessionId) => stopSession(sessionId)));
    if (stops.some((result) => result.status === "fulfilled")) {
      // The running state of the task and its sub-tasks is the list's, which the stop changes.
      void queryClient.invalidateQueries({ queryKey: globalTaskKeys.all });
    }
    if (failed || stops.some((result) => result.status === "rejected")) {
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
  // An empty age, from a timestamp that can't be read, shows nothing, as no age does.
  const age = watch.checking ? null : checkedAgeLabel(watch.lastCheckedAt, nowMs) || null;
  const accessibleName = watchAccessibleName(watch.name, age, watch.checking === true);
  return (
    <span
      role="img"
      data-testid="agent-activity-watch"
      title={watch.name}
      aria-label={accessibleName}
      className={WATCH_CHIP_CLASS}
    >
      {watch.checking ? (
        <RunningDot className="size-3" />
      ) : (
        <Icon className={cn("size-3 shrink-0", source?.iconClassName)} aria-hidden />
      )}
      <span className="min-w-0 truncate">{watchSourceLabel(watch)}</span>
      {age !== null && <span className="shrink-0 text-xs text-muted-foreground/80">{age}</span>}
    </span>
  );
}
