import { useQueries, useQueryClient } from "@tanstack/react-query";
import {
  CheckIcon,
  CircleIcon,
  ClockIcon,
  EyeIcon,
  ExternalLinkIcon,
  SquareIcon,
  TriangleAlertIcon,
} from "lucide-react";
import { type ComponentType, useCallback, useEffect, useRef, useState } from "react";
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
  isAutomationRunning,
  isSourceWatch,
  runningTasksOf,
  runningWorkStartedAt,
  startedAgoLabel,
  tasksFiledByWatches,
  automationChipLabel,
  scheduledWatchSourceCount,
  watchAccessibleName,
  watchCheckedAt,
  watchSourceOf,
  workerSessionIds,
  workerSessionsOf,
  workersToStop,
} from "@/shell/agentTasks/agentActivity";
import { lastRunSkippedForOfflineHost, type ScheduledTask } from "@/lib/scheduledTasksApi";
import { describeRunFailure } from "@/lib/scheduleText";
import {
  automationNextRun,
  automationScheduleSummary,
} from "@/components/scheduled/automationSummary";
import { useAgentWatchRuns } from "@/shell/agentTasks/useAgentWatchRuns";
import { getSession, stopSession } from "@/lib/sessionsApi";
import { useNavigate } from "@/lib/routing";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { useOpenedTaskIds } from "@/store/taskOpened";
import { cn } from "@/lib/utils";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { SelectionBarSizers, SizerText } from "@/components/selectionBar/SelectionBarSizers";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import { newestStartedFirst, useActivityTrayFit } from "@/shell/agentTasks/activityTrayFit";
import { ComposerChipRow } from "./ChatComposer";

const NO_ROWS: readonly GlobalTask[] = [];

/**
 * Styled like the composer's local-review chips. Task chips share the row and truncate their
 * titles down to a readable minimum.
 */
const CHIP_CLASS =
  "flex min-w-[4.5rem] shrink items-center justify-center gap-1 rounded-full border border-border bg-muted px-2 py-0.5 text-sm text-muted-foreground max-w-[220px]";

/** A source chip opens its automation. Its label truncates when the row is too narrow for it. */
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
 * Its top margin is cleared, because the composer's -mt-1 would pull the row into the element
 * above it. On a phone a composer tray is that element, and the row's own variant sets the margin
 * there. The phone composer overlays the scrolling chat, so the row takes the page background to
 * hide the chat text that passes under it. The after-pseudo carries that background down behind
 * the composer card's top corners (30px radius when collapsed), which sit just below the row. The
 * card paints over it, and with no row there is no pseudo.
 */
const TRAY_ROW_CLASS =
  "max-md:min-h-11 max-md:mt-0 max-md:items-center max-md:bg-background max-md:py-0 max-md:after:pointer-events-none max-md:after:absolute max-md:after:inset-x-0 max-md:after:top-full max-md:after:h-[30px] max-md:after:bg-background max-md:after:content-['']";

/**
 * The row above an agent chat's composer: its running tasks, the automations it has, and the
 * tasks its watches just filed. Nothing shows when none of those exist.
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
  const { automations, runsByWatch } = useAgentWatchRuns(boardId);
  const nowMs = useNow().getTime();
  const filedIds = tasksFiledByWatches(runsByWatch, boardId, nowMs);
  const opened = useOpenedTaskIds();

  const running = newestStartedFirst(runningTasksOf(rows));
  const runningIds = new Set(running.map((row) => row.id));
  // A filed task leaves the tray once the person opens it; a done one isn't activity any more.
  const filed = rows.filter(
    (row) =>
      row.state !== "done" &&
      !runningIds.has(row.id) &&
      filedIds.has(row.id) &&
      !opened.has(row.id),
  );
  if (running.length === 0 && automations.length === 0 && filed.length === 0) return null;

  const trayTasks: TrayTask[] = [
    ...running.map((row) => ({
      row,
      running: true,
      isNew: filedIds.has(row.id) && !opened.has(row.id),
    })),
    ...filed.map((row) => ({ row, running: false, isNew: true })),
  ];
  return (
    <AgentActivityRow
      tasks={trayTasks}
      automations={automations}
      nowMs={nowMs}
      conversationId={conversationId}
      refreshRow={refreshRow}
      onOpen={(row) => void openGlobalTask(row, navigate, conversationId)}
    />
  );
}

/** A task chip the tray may show: running ones newest-started first, then just-filed ones. */
interface TrayTask {
  row: GlobalTask;
  running: boolean;
  /** Filed by a watch and not opened in this browser yet. */
  isNew: boolean;
}

/**
 * The tray's one row. Task chips sit on the left and source chips on the right; when they don't
 * all fit, the sources merge into "Watching N" and the tasks that don't fit go into "+N more".
 */
function AgentActivityRow({
  tasks,
  automations,
  nowMs,
  conversationId,
  refreshRow,
  onOpen,
}: {
  tasks: readonly TrayTask[];
  automations: readonly ScheduledTask[];
  nowMs: number;
  conversationId: string | null;
  refreshRow: (id: string) => Promise<GlobalTask | null>;
  onOpen: (row: GlobalTask) => void;
}) {
  const navigate = useNavigate();
  const rowRef = useRef<HTMLDivElement>(null);
  // The open menus and hover cards, by chip. While any is open the fit holds, so the chip it
  // hangs from doesn't move or fold away under it.
  const [holds, setHolds] = useState<ReadonlySet<string>>(() => new Set());
  const setHold = useCallback((key: string, open: boolean) => {
    setHolds((current) => {
      if (current.has(key) === open) return current;
      const next = new Set(current);
      if (open) next.add(key);
      else next.delete(key);
      return next;
    });
  }, []);
  const fit = useActivityTrayFit(rowRef, tasks.length, useIsMobileViewport(), holds.size > 0);
  const shownTasks = fit.tasksMerged ? [] : tasks.slice(0, fit.shownTasks);
  const hiddenTasks = fit.tasksMerged ? [] : tasks.slice(fit.shownTasks);
  return (
    <ComposerChipRow
      ref={rowRef}
      className={cn(
        "relative flex-nowrap justify-between gap-1.5 overflow-x-clip overflow-y-visible whitespace-nowrap",
        TRAY_ROW_CLASS,
        // On a phone a composer tray sits above the row and tucks 16px under it, so the row
        // starts at the tray's bottom edge.
        "[.composer-subagent-surface+&]:mt-4",
      )}
      data-testid="agent-activity-tray"
    >
      {/* The tasks keep at least one chip's width, so the source chips shrink before a task is
          hidden. With no tasks the group isn't there, so the row pays no gap for it. */}
      {tasks.length > 0 && (
        <div
          className="flex min-w-[4.5rem] flex-1 items-center gap-1.5 overflow-x-clip overflow-y-visible"
          data-testid="agent-activity-tasks"
        >
          {shownTasks.map(({ row, running, isNew }) => (
            <TaskChip
              key={row.id}
              row={row}
              running={running}
              isNew={isNew}
              conversationId={conversationId}
              onOpen={() => onOpen(row)}
              refreshRow={refreshRow}
              holdKey={`task:${row.id}`}
              setHold={setHold}
            />
          ))}
          {(fit.tasksMerged || hiddenTasks.length > 0) && (
            <WorkingOnMenu
              tasks={tasks}
              hidden={fit.tasksMerged ? tasks : hiddenTasks}
              merged={fit.tasksMerged}
              onOpen={onOpen}
              setHold={setHold}
            />
          )}
        </div>
      )}
      {automations.length > 0 && (
        <div
          className={cn(
            "flex min-w-0 shrink items-center gap-1.5",
            tasks.length === 0 && "ml-auto",
          )}
          data-testid="agent-activity-sources"
        >
          {fit.sourcesMerged ? (
            <WatchingMenu
              automations={automations}
              nowMs={nowMs}
              navigate={navigate}
              setHold={setHold}
            />
          ) : (
            automations.map((automation) => (
              <AutomationChip
                key={automation.id}
                automation={automation}
                nowMs={nowMs}
                navigate={navigate}
                setHold={setHold}
              />
            ))
          )}
        </div>
      )}
      <TraySizers tasks={tasks} automations={automations} nowMs={nowMs} />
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
  holdKey,
  setHold,
}: {
  row: GlobalTask;
  running: boolean;
  /** Filed by a watch and not opened in this browser yet. */
  isNew: boolean;
  conversationId: string | null;
  onOpen: () => void;
  refreshRow: (id: string) => Promise<GlobalTask | null>;
  holdKey: string;
  setHold: (key: string, open: boolean) => void;
}) {
  useReleaseHoldOnUnmount(holdKey, setHold);
  return (
    <HoverCard openDelay={250} closeDelay={100} onOpenChange={(open) => setHold(holdKey, open)}>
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
        {isNew && <NewTaskDot />}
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
            const state = sub.state === "done" ? "done" : sub.spinning ? "running" : "not-started";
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

/**
 * An automation's icon: its source's icon for a watch of one, else an eye for a trigger that names
 * no source, else the clock the Automations page uses for a schedule, which a sweep of several
 * sources keeps too.
 */
function automationIcon(task: ScheduledTask): {
  Icon: ComponentType<{ className?: string }>;
  iconClassName?: string;
} {
  if (scheduledWatchSourceCount(task) > 1) return { Icon: ClockIcon };
  const source = watchSourceOf(task);
  const fallback = isSourceWatch(task) ? EyeIcon : ClockIcon;
  return { Icon: source?.icon ?? fallback, iconClassName: source?.iconClassName };
}

/**
 * An automation's chip; it opens the automation, whose page lists its runs. Its hover card has
 * the full name, which the chip cuts short.
 */
function AutomationChip({
  automation,
  nowMs,
  navigate,
  setHold,
}: {
  automation: ScheduledTask;
  nowMs: number;
  navigate: (to: string) => void;
  setHold: (key: string, open: boolean) => void;
}) {
  const holdKey = `automation:${automation.id}`;
  useReleaseHoldOnUnmount(holdKey, setHold);
  const { Icon, iconClassName } = automationIcon(automation);
  // A check in progress shows its spinner, and no age until it finishes.
  // An empty age, from a timestamp that can't be read, shows nothing, as no age does.
  const age = isAutomationRunning(automation)
    ? null
    : checkedAgeLabel(watchCheckedAt(automation), nowMs) || null;
  const accessibleName = watchAccessibleName(automation.name, age, isAutomationRunning(automation));
  return (
    <HoverCard openDelay={250} closeDelay={100} onOpenChange={(open) => setHold(holdKey, open)}>
      <HoverCardTrigger asChild>
        <button
          type="button"
          data-testid="agent-activity-watch"
          aria-label={accessibleName}
          className={cn(
            WATCH_CHIP_CLASS,
            "cursor-pointer hover:text-foreground",
            TOUCH_TARGET_CLASS,
          )}
          onClick={() => navigate(`/automations/${encodeURIComponent(automation.id)}`)}
        >
          {isAutomationRunning(automation) ? (
            <RunningDot className="size-3" />
          ) : (
            <Icon className={cn("size-3 shrink-0", iconClassName)} aria-hidden />
          )}
          <span className="min-w-0 truncate">{automationChipLabel(automation)}</span>
          {age !== null && <span className="shrink-0 text-xs text-muted-foreground/80">{age}</span>}
        </button>
      </HoverCardTrigger>
      <HoverCardContent
        data-testid="agent-activity-watch-card"
        className="w-80 max-w-[calc(100vw-2rem)] break-words"
        align="end"
      >
        <AutomationHoverDetail automation={automation} nowMs={nowMs} navigate={navigate} />
      </HoverCardContent>
    </HoverCard>
  );
}

/** The dot on a task an automation filed that the person hasn't opened yet. */
function NewTaskDot({ title = "Filed by an automation, not opened yet" }: { title?: string }) {
  return (
    <span
      data-testid="agent-activity-new"
      title={title}
      className="size-1.5 shrink-0 rounded-full bg-primary"
    />
  );
}

/** A merged chip: the chip style, the whole chip one button that opens its menu. */
const MERGED_CHIP_CLASS = cn(
  "flex shrink-0 cursor-pointer items-center gap-1 rounded-full border border-border bg-muted px-2 py-0.5 text-sm text-muted-foreground hover:text-foreground",
  TOUCH_TARGET_CLASS,
);

/** "3 running", or "2 new" for a tray of just-filed tasks. */
function tasksCountLabel(tasks: readonly TrayTask[]): string {
  const running = tasks.filter((task) => task.running).length;
  return running > 0 ? `${running} running` : `${tasks.length} new`;
}

/** "task" or "tasks" for `count` of them. */
function taskNoun(count: number): string {
  return count === 1 ? "task" : "tasks";
}

/**
 * A merged task chip's accessible name, which starts with its visible label: "+5 more running
 * tasks", "+1 more task, including a new one", "3 running tasks", "1 new task", or "1 running,
 * 3 tasks, including new ones".
 */
function mergedTasksAccessibleName(
  label: string,
  tasks: readonly TrayTask[],
  merged: boolean,
): string {
  const running = tasks.filter((task) => task.running).length;
  const newCount = tasks.filter((task) => task.isNew).length;
  const news =
    newCount === 0 ? "" : newCount === 1 ? ", including a new one" : ", including new ones";
  // "N running" and "N new" already say what kind of tasks they count.
  if (merged && running > 0 && running < tasks.length) {
    return `${label}, ${tasks.length} ${taskNoun(tasks.length)}${news}`;
  }
  if (merged) {
    return running > 0
      ? `${label} ${taskNoun(running)}${news}`
      : `${label} ${taskNoun(tasks.length)}`;
  }
  const noun = taskNoun(tasks.length);
  return `${label} ${running === tasks.length ? `running ${noun}` : noun}${news}`;
}

/** Hands a chip's hold back when the chip goes while its menu or card is open. */
function useReleaseHoldOnUnmount(key: string, setHold: (key: string, open: boolean) => void) {
  useEffect(() => () => setHold(key, false), [key, setHold]);
}

/**
 * The tasks that don't fit: "+N more" after the task chips, or on a phone "N running" in place of
 * them. Its menu lists every task in the tray with its step, and opens one as its chip does.
 */
function WorkingOnMenu({
  tasks,
  hidden,
  merged,
  onOpen,
  setHold,
}: {
  tasks: readonly TrayTask[];
  hidden: readonly TrayTask[];
  merged: boolean;
  onOpen: (row: GlobalTask) => void;
  setHold: (key: string, open: boolean) => void;
}) {
  useReleaseHoldOnUnmount("working-on", setHold);
  const isMobile = useIsMobileViewport();
  const running = tasks.filter((task) => task.running);
  const filed = tasks.filter((task) => !task.running);
  const label = merged ? tasksCountLabel(tasks) : `+${hidden.length} more`;
  const accessibleName = mergedTasksAccessibleName(label, hidden, merged);
  const item = ({ row, running: isRunning, isNew }: TrayTask) => (
    <DropdownMenuItem
      key={row.id}
      data-testid="agent-activity-menu-task"
      className="mobile-touch-target"
      onSelect={() => onOpen(row)}
    >
      {isRunning ? (
        <RunningDot className="size-3" />
      ) : (
        <CircleIcon className="size-3 shrink-0" aria-hidden />
      )}
      <span className="min-w-0 max-w-56 truncate">{row.title}</span>
      {isNew && <NewTaskDot />}
      {isRunning && (
        <span className="ml-auto min-w-0 max-w-48 truncate pl-4 text-xs text-muted-foreground">
          {row.step ?? "Running"}
        </span>
      )}
    </DropdownMenuItem>
  );
  return (
    <DropdownMenu onOpenChange={(open) => setHold("working-on", open)}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          data-hit-kind={merged ? "tasks" : "more"}
          data-testid={merged ? "agent-activity-running-count" : "agent-activity-more"}
          aria-label={accessibleName}
          className={MERGED_CHIP_CLASS}
        >
          {running.length > 0 ? (
            <RunningDot className="size-3" />
          ) : (
            <CircleIcon className="size-3 shrink-0" aria-hidden />
          )}
          {label}
          {hidden.some((task) => task.isNew) && (
            <NewTaskDot title="Hides a task an automation filed, not opened yet" />
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align="start"
        data-testid="agent-activity-working-menu"
        className={cn(isMobile && "max-w-[calc(100vw-2rem)]")}
      >
        {running.length > 0 && <DropdownMenuLabel>Working on {running.length}</DropdownMenuLabel>}
        {running.map(item)}
        {filed.length > 0 && (
          <>
            {running.length > 0 && <DropdownMenuSeparator />}
            <DropdownMenuLabel>Just filed</DropdownMenuLabel>
            {filed.map(item)}
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * The sources merged into "Watching N": the spinner while any is being checked, else an eye. Its
 * menu lists each source with when it was last checked, and links to Automations.
 */
function WatchingMenu({
  automations,
  nowMs,
  navigate,
  setHold,
}: {
  automations: readonly ScheduledTask[];
  nowMs: number;
  navigate: (to: string) => void;
  setHold: (key: string, open: boolean) => void;
}) {
  useReleaseHoldOnUnmount("watching", setHold);
  const isMobile = useIsMobileViewport();
  const checking = automations.some(isAutomationRunning);
  return (
    <DropdownMenu onOpenChange={(open) => setHold("watching", open)}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          data-hit-kind="watching"
          data-testid="agent-activity-watching"
          aria-label={`Watching ${automations.length} sources${checking ? ", checking" : ""}`}
          className={MERGED_CHIP_CLASS}
        >
          {checking ? (
            <RunningDot className="size-3" />
          ) : (
            <EyeIcon className="size-3 shrink-0" aria-hidden />
          )}
          Watching {automations.length}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        side="top"
        align="end"
        data-testid="agent-activity-watching-menu"
        className={cn(isMobile && "max-w-[calc(100vw-2rem)]")}
      >
        <DropdownMenuLabel>Watching {automations.length}</DropdownMenuLabel>
        {automations.map((automation) => {
          const { Icon, iconClassName } = automationIcon(automation);
          return (
            <HoverCard key={automation.id} openDelay={250} closeDelay={100}>
              <HoverCardTrigger asChild>
                <DropdownMenuItem
                  data-testid="agent-activity-menu-source"
                  className="mobile-touch-target"
                  onSelect={() => navigate(`/automations/${encodeURIComponent(automation.id)}`)}
                >
                  {isAutomationRunning(automation) ? (
                    <RunningDot className="size-3" />
                  ) : (
                    <Icon className={cn("size-3 shrink-0", iconClassName)} aria-hidden />
                  )}
                  <span className="min-w-0 max-w-56 truncate">
                    {automationChipLabel(automation)}
                  </span>
                  <span className="ml-auto shrink-0 pl-4 text-xs text-muted-foreground">
                    {lastCheckedLabel(automation, nowMs)}
                  </span>
                </DropdownMenuItem>
              </HoverCardTrigger>
              <HoverCardContent
                data-testid="agent-activity-watch-card"
                side="left"
                align="start"
                className="w-80 max-w-[calc(100vw-2rem)] break-words"
              >
                <AutomationHoverDetail automation={automation} nowMs={nowMs} navigate={navigate} />
              </HoverCardContent>
            </HoverCard>
          );
        })}
        <DropdownMenuSeparator />
        <DropdownMenuItem className="mobile-touch-target" onSelect={() => navigate("/automations")}>
          Manage in Automations
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * An automation's hover card: its icon and full name, what it watches or when it runs, when it
 * last checked and runs next, where a watch's matches go, why its last run failed, and a link
 * to its page.
 */
function AutomationHoverDetail({
  automation,
  nowMs,
  navigate,
}: {
  automation: ScheduledTask;
  nowMs: number;
  navigate: (to: string) => void;
}) {
  const running = isAutomationRunning(automation);
  const { Icon, iconClassName } = automationIcon(automation);
  const next = running ? null : automationNextRun(automation, new Date(nowMs));
  const checked = lastCheckedLabel(automation, nowMs);
  const status = running
    ? checked
    : next
      ? `${checkedPhrase(checked)} · next run ${next}`
      : checkedPhrase(checked);
  const agentName = automation.omniAgent?.name;
  const failed =
    automation.lastRunStatus === "failed" || lastRunSkippedForOfflineHost(automation)
      ? describeRunFailure(automation.lastRunErrorCode, automation.lastRunStatus ?? "failed").reason
      : null;
  return (
    <>
      <p className="flex items-center gap-1.5 text-sm font-medium">
        {running ? (
          <RunningDot className="size-3" />
        ) : (
          <Icon className={cn("size-3 shrink-0", iconClassName)} aria-hidden />
        )}
        <span className="min-w-0">{automation.name}</span>
      </p>
      <p className="mt-1 text-xs text-muted-foreground">{automationScheduleSummary(automation)}</p>
      <p className="mt-1 text-xs text-muted-foreground">{status}</p>
      {isSourceWatch(automation) && (
        <p className="mt-1 text-xs text-muted-foreground">
          New matches become tasks on {agentName ? `${agentName}'s` : "the agent's"} board
        </p>
      )}
      {failed && (
        <p className="mt-1 flex items-start gap-1 text-xs text-status-red">
          <TriangleAlertIcon className="mt-0.5 size-3 shrink-0" aria-hidden />
          <span>Last check failed: {failed}</span>
        </p>
      )}
      <div className="mt-2 flex items-center gap-1">
        <Button
          variant="outline"
          size="sm"
          onClick={() => navigate(`/automations/${encodeURIComponent(automation.id)}`)}
        >
          <ExternalLinkIcon />
          Open automation
        </Button>
      </div>
    </>
  );
}

/** "Last checked 2 min ago", or "Not checked yet" as is. */
function checkedPhrase(label: string): string {
  return label === "Not checked yet" ? label : `Last checked ${label}`;
}

/** "Checking now", "2 min ago", or "Not checked yet". */
function lastCheckedLabel(automation: ScheduledTask, nowMs: number): string {
  if (isAutomationRunning(automation)) return "Checking now";
  const checkedAt = watchCheckedAt(automation);
  if (checkedAt == null) return "Not checked yet";
  return startedAgoLabel(checkedAt * 1000, nowMs);
}

/**
 * Copies of every chip the row may show, at their natural widths, for the fit to measure:
 * each task chip, each source chip, "Watching N", and "+N more" at its widest count with the dot.
 */
function TraySizers({
  tasks,
  automations,
  nowMs,
}: {
  tasks: readonly TrayTask[];
  automations: readonly ScheduledTask[];
  nowMs: number;
}) {
  return (
    <SelectionBarSizers>
      {tasks.map(({ row, isNew }) => (
        <span key={`task-${row.id}`} data-tray-size="task" className={CHIP_CLASS}>
          <span className="flex min-w-0 items-center gap-1">
            <span className="size-3 shrink-0" />
            <span className="truncate">
              <SizerText text={row.title} />
            </span>
          </span>
          {isNew && <span className="size-1.5 shrink-0" />}
        </span>
      ))}
      {automations.map((automation) => {
        const age = isAutomationRunning(automation)
          ? null
          : checkedAgeLabel(watchCheckedAt(automation), nowMs) || null;
        return (
          <span
            key={`source-${automation.id}`}
            data-tray-size="source"
            className={WATCH_CHIP_CLASS}
          >
            <span className="size-3 shrink-0" />
            <span className="min-w-0 truncate">
              <SizerText text={automationChipLabel(automation)} />
            </span>
            {age !== null && (
              <span className="shrink-0 text-xs">
                <SizerText text={age} />
              </span>
            )}
          </span>
        );
      })}
      <span data-tray-size="watching" className={MERGED_CHIP_CLASS}>
        <span className="size-3 shrink-0" />
        <SizerText text={`Watching ${automations.length}`} />
      </span>
      <span data-tray-size="more" className={MERGED_CHIP_CLASS}>
        <span className="size-3 shrink-0" />
        <SizerText text={`+${tasks.length} more`} />
        <span className="size-1.5 shrink-0" />
      </span>
    </SelectionBarSizers>
  );
}
