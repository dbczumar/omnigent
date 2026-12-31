import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDownIcon, ChevronRightIcon, CircleDashedIcon } from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";

import { FilePathAwareMessageResponse } from "@/components/blocks/ChatMarkdown";
import { RunningDot } from "@/components/RunningDot";
import { UrgentMark } from "@/components/TicketPriority";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { useTaskFiledUpdates } from "@/hooks/useTaskFiledUpdates";
import { useTaskTicketUpdates } from "@/hooks/useTaskTicketUpdates";
import { useTaskWorkerUpdates } from "@/hooks/useTaskWorkerUpdates";
import {
  approvalWait,
  askKey,
  type GlobalTask,
  type RecoveryAsk,
  globalTaskKeys,
  handOffStatus,
  isBoardBookkeeping,
  isNotStarted,
  listTasks,
  PAUSED_BUDGET_REASON,
  taskAsks,
  type TaskListScope,
} from "@/lib/globalTasksApi";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { ABBREVIATION_END } from "@/lib/sentences";
import { AgentMark } from "@/pages/globalTasks/AgentMark";
import { AnswerInPlace } from "@/pages/globalTasks/AnswerInPlace";
import { currentAgentOf } from "@/pages/globalTasks/taskAgent";
import { RecoveryAnswers, recoveryAskKey } from "@/pages/globalTasks/RecoveryAnswers";
import { SubTaskCount, SubTaskToggle, subTaskCount } from "@/pages/globalTasks/SubTaskParts";
import { taskSource } from "@/pages/globalTasks/taskSource";
import { TaskSourceMark } from "@/pages/globalTasks/TaskSourceMark";
import {
  type GroupBy,
  hasProject,
  isOverdue,
  recoveryKey,
  type TaskGroups,
} from "@/pages/globalTasks/taskGrouping";
import { formatWhen, formatWhenFull } from "@/pages/globalTasks/taskWhen";
import {
  briefForViewer,
  latestUpdateMayBeCut,
  plainBrief,
  questionForViewer,
  splitAskContext,
} from "@/projectHome/factoryTicketLabels";
import { projectHomePath } from "@/projectHome/projectHomeNavigation";
import { currentBriefWording } from "@/shell/agentTasks/taskBriefWording";
import { ProjectRowIcon } from "@/shell/ProjectPicker";

/** A fallback for what the streams miss, such as a task newly filed for the viewer. */
const TASK_LIST_REFETCH_MS = 30_000;

/** The one query behind every task list: the Tasks page, an agent's Tasks tab, a project page. */
export function useTaskList(scope: TaskListScope | null) {
  const queryClient = useQueryClient();
  const queryKey = globalTaskKeys.scope(scope ?? { doneDays: 0, project: "" });
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => listTasks(scope as TaskListScope, signal),
    enabled: scope != null,
    refetchInterval: TASK_LIST_REFETCH_MS,
  });
  useTaskWorkerUpdates(queryKey, scope != null ? query.data?.data : undefined);
  useTaskTicketUpdates(queryKey, scope != null ? query.data?.data : undefined);
  // A task filed or moved on this board shows now; the poll stays as the fallback.
  useTaskFiledUpdates(() => {
    void queryClient.invalidateQueries({ queryKey, exact: true }, { cancelRefetch: false });
  });
  return query;
}

/** Per-row additions a host passes in, so every list renders the same row. */
export interface TaskRowContext {
  viewerId?: string | null;
  /** Who asked for the task, when the list mixes requesters. */
  requesterOf?: (task: GlobalTask) => string | null;
  /** More about the task for the row's hover, such as an agent's task cost. */
  extraOf?: (task: GlobalTask) => string | null;
  /** The question a stalled task is answered through; the list reads it for its rows. */
  recoveryOf?: (task: GlobalTask) => RecoveryAsk | null;
}

const NO_ROW_CONTEXT: TaskRowContext = {};

/**
 * Every task row's columns, as in Linear's issue rows: state icon, title (the only one that
 * stretches), category, source, agent and date. Source, agent and date keep fixed widths at the
 * right edge, so they line up on every row; the category takes only its chip's width, up to
 * 132px, and gives the rest to the title. A narrow list moves category, source, agent and date
 * to a second line under the title.
 */
export const TASK_ROW_GRID =
  "grid grid-cols-[15px_minmax(0,1fr)_fit-content(132px)_18px_18px_58px] items-center gap-x-2.5 @max-[640px]:grid-cols-[15px_minmax(0,1fr)] @max-[640px]:gap-y-1";

/** Left padding of a top-level row: room for a sub-task arrow beside the state icon. */
const ROW_INDENT_PX = 28;
/** Each sub-task level's extra indent. */
export const SUBTASK_INDENT_PX = 22;

type RowState = "needs-you" | "in-progress" | "to-do" | "done" | "canceled";

/** A row's or group's colored state icon. */
export function TaskStateIcon({
  state,
  className,
  label,
  decorative = false,
}: {
  state: RowState;
  className?: string;
  /** Read in place of the state's name, as "Finished" for a card's finished sub-task. */
  label?: string;
  /** Hidden from assistive tech, for a state the text beside it already names. */
  decorative?: boolean;
}) {
  const icon = cn("size-[15px] shrink-0", className);
  const named = (name: string) =>
    decorative ? { "aria-hidden": true } : { "aria-label": name, role: "img" };
  if (state === "needs-you")
    return (
      <svg viewBox="0 0 16 16" className={icon} {...named("Needs you")}>
        <circle cx="8" cy="8" r="6.25" fill="none" stroke="var(--primary)" strokeWidth="1.5" />
        <circle cx="8" cy="8" r="3" fill="var(--primary)" />
      </svg>
    );
  if (state === "in-progress")
    return (
      <svg viewBox="0 0 16 16" className={icon} {...named("In progress")}>
        <circle cx="8" cy="8" r="6.25" fill="none" stroke="var(--status-blue)" strokeWidth="1.5" />
        <path d="M8 3.5a4.5 4.5 0 0 1 0 9z" fill="var(--status-blue)" />
      </svg>
    );
  if (state === "to-do")
    // The board's own To do icon, so work nobody has picked up reads the same everywhere.
    return <CircleDashedIcon className={cn(icon, "text-muted-foreground")} {...named("To do")} />;
  if (state === "canceled")
    return (
      <svg viewBox="0 0 16 16" className={icon} {...named("Canceled")}>
        <circle cx="8" cy="8" r="7" fill="var(--muted-foreground)" />
        <path
          d="m5.5 5.5 5 5m0-5-5 5"
          fill="none"
          stroke="var(--background)"
          strokeWidth="1.6"
          strokeLinecap="round"
        />
      </svg>
    );
  return (
    <svg viewBox="0 0 16 16" className={icon} {...named(label ?? "Done")}>
      <circle cx="8" cy="8" r="7" fill="var(--status-green)" />
      <path
        d="m5 8.2 2 2 4-4.2"
        fill="none"
        stroke="#fff"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

/**
 * Grouped tasks, as every task list shows them: Needs you on top, then the active groups,
 * then Done folded away. The rows lay out by the list's own width, not the screen's, so a
 * side panel gets the same compact rows a phone does.
 */
export function TaskList({
  groups,
  lit = null,
  needsYouLead = null,
  onOpen,
  context: hostContext = NO_ROW_CONTEXT,
  doneFold,
}: {
  groups: TaskGroups;
  /** How the groups were made; every section heads the same way whatever it is. */
  grouping: GroupBy;
  /** Other things waiting on the viewer, such as tool approvals, shown first under Needs you. */
  needsYouLead?: { count: number; content: ReactNode } | null;
  /** The row to light up, as a just-filed task. */
  lit?: string | null;
  onOpen: (task: GlobalTask) => void;
  context?: TaskRowContext;
  /** Whether Done is unfolded, for a host that needs to know; the list keeps it otherwise. */
  doneFold?: { open: boolean; onOpenChange: (open: boolean) => void };
}) {
  const context = useMemo(
    () => ({
      ...hostContext,
      recoveryOf: (task: GlobalTask) => groups.recoveries.get(recoveryKey(task)) ?? null,
    }),
    [hostContext, groups.recoveries],
  );
  const [ownDoneOpen, setOwnDoneOpen] = useState(false);
  const { open: doneOpen, onOpenChange: setDoneOpen } = doneFold ?? {
    open: ownDoneOpen,
    onOpenChange: setOwnDoneOpen,
  };
  // Canceled tasks fold in with Done but weren't done, so the count leaves them out.
  const doneCount = groups.done.filter((task) => !task.canceled).length;
  return (
    <div className="@container flex flex-col gap-[18px]" data-testid="global-tasks-list">
      {(groups.needsYou.length > 0 || needsYouLead != null) && (
        <TaskGroup
          id="needs-you"
          title="Needs you"
          state="needs-you"
          count={groups.needsYou.length + (needsYouLead?.count ?? 0)}
        >
          {needsYouLead?.content}
          {groups.needsYou.map((task) => (
            <TaskRowWithSubTasks
              key={`${task.project_id}:${task.id}`}
              task={task}
              lit={task.id === lit}
              onOpen={onOpen}
              context={context}
            />
          ))}
        </TaskGroup>
      )}
      {groups.active.map((group) => (
        <TaskGroup
          key={group.key}
          id={`group-${group.key}`}
          title={group.title}
          state={group.state}
          icon={
            group.kind === "project" ? (
              <ProjectRowIcon className="size-[15px]" />
            ) : group.kind === "agent" ? (
              // Keeps the title in line with the other groups' titles.
              <span aria-hidden="true" className="size-[15px] shrink-0" />
            ) : undefined
          }
          count={group.tasks.length}
        >
          {group.tasks.map((task) => (
            <TaskRowWithSubTasks
              key={`${task.project_id}:${task.id}`}
              task={task}
              lit={task.id === lit}
              onOpen={onOpen}
              context={context}
            />
          ))}
        </TaskGroup>
      ))}
      {groups.done.length > 0 && (
        <TaskGroup
          id="done"
          testId="global-tasks-done"
          title="Done"
          state="done"
          count={doneCount}
          muted
          open={doneOpen}
          onOpenChange={setDoneOpen}
        >
          {groups.done.map((task) => (
            <TaskRowWithSubTasks
              key={`${task.project_id}:${task.id}`}
              task={task}
              onOpen={onOpen}
              context={context}
            />
          ))}
        </TaskGroup>
      )}
    </div>
  );
}

/** A group: a quiet bar with its icon and count, which folds the rows under it. */
function TaskGroup({
  id,
  testId = `global-tasks-${id}`,
  title,
  state,
  icon,
  count,
  muted = false,
  open: controlledOpen,
  onOpenChange,
  children,
}: {
  id: string;
  testId?: string;
  title: string;
  state: RowState;
  /** Replaces the state icon, for a project or agent group, which mixes states. */
  icon?: ReactNode;
  count: number;
  /** Done's bar: no fill, gray text. */
  muted?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  children: ReactNode;
}) {
  const [ownOpen, setOwnOpen] = useState(true);
  const open = controlledOpen ?? ownOpen;
  const setOpen = onOpenChange ?? setOwnOpen;
  const Chevron = open ? ChevronDownIcon : ChevronRightIcon;
  return (
    <section className="flex flex-col" data-testid={testId}>
      <h2 className="m-0">
        <button
          type="button"
          className={cn(
            "flex h-[34px] w-full items-center gap-2 rounded-lg pr-2.5 pl-1.5 text-left text-sm font-semibold",
            muted ? "text-muted-foreground hover:bg-muted" : "bg-muted text-foreground",
          )}
          aria-expanded={open}
          aria-label={`${title}, ${count}`}
          data-testid={`task-group-toggle-${id}`}
          onClick={() => setOpen(!open)}
        >
          <Chevron className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          {icon === undefined ? <TaskStateIcon state={state} /> : icon}
          <span>{title}</span>
          <span className="font-normal text-muted-foreground tabular-nums">{count}</span>
        </button>
      </h2>
      {open && <div className="flex flex-col">{children}</div>}
    </section>
  );
}

/**
 * A task row with its sub-tasks under it while the arrow has them open. Each sub-task is a row
 * of its own one step in, so it takes the same columns and opens the same way.
 */
function TaskRowWithSubTasks({
  task,
  lit = false,
  onOpen,
  context,
}: {
  task: GlobalTask;
  lit?: boolean;
  onOpen: (task: GlobalTask) => void;
  context: TaskRowContext;
}) {
  const [subTasksOpen, setSubTasksOpen] = useState(false);
  const count = subTaskCount(task);
  // Close when the last live sub-task goes, so a later one doesn't reopen the list by itself.
  if (count == null && subTasksOpen) setSubTasksOpen(false);
  return (
    <>
      <TaskRow
        task={task}
        lit={lit}
        onOpen={onOpen}
        context={context}
        leading={
          count != null ? (
            <SubTaskToggle task={task} open={subTasksOpen} onOpenChange={setSubTasksOpen} />
          ) : null
        }
        titleAfter={
          count != null ? <SubTaskCount task={task} done={count.done} total={count.total} /> : null
        }
      />
      {count != null &&
        subTasksOpen &&
        (task.sub_tasks ?? [])
          // Same rows the count covers, so "1/3" never opens onto four.
          .filter((subTask) => !subTask.canceled)
          .map((subTask) => (
            <TaskRow
              key={`${subTask.project_id}:${subTask.id}`}
              task={subTask}
              onOpen={onOpen}
              context={context}
              depth={1}
            />
          ))}
    </>
  );
}

/** Keeps a click on a link or file path inside the question from also opening the task. */
function stopFromControl(event: {
  target: EventTarget;
  currentTarget: Element;
  stopPropagation: () => void;
}) {
  // Only a control inside the question: a click anywhere else on the row opens the task.
  const control =
    event.target instanceof Element ? event.target.closest("a, button, [role='button']") : null;
  if (control && event.currentTarget.contains(control)) event.stopPropagation();
}

/** An ask's question alone: the sentence that asks it, without the lead-up or what follows. */
export function shortQuestion(text: string): string {
  return questionSentence(text).replace(/\s+/g, " ");
}

/**
 * {@link shortQuestion} as Markdown: its line breaks stay, so a list in the question still
 * renders as a list.
 */
export function questionSentence(text: string): string {
  const source = text.trim();
  // Inside code, "?" and "." belong to the code, not the sentence.
  let ticks = 0;
  let start = 0;
  for (let i = 0; i < source.length; i += 1) {
    const char = source[i];
    if (char === "`") {
      ticks += 1;
      continue;
    }
    if (ticks % 2 === 1) continue;
    const next = source[i + 1];
    // A "?" mid-word, as in a URL's query, doesn't end the question.
    if (char === "?" && (next === undefined || /[\s)"'\]]/.test(next))) {
      // The options listed right under a question are part of it.
      const options = /(?:\n+[ \t]*(?:[-*+]|\d+[.)])[ \t]+[^\n]*)+/y;
      options.lastIndex = i + 1;
      const end = options.test(source) ? options.lastIndex : i + 1;
      return source.slice(start, end).trim();
    }
    if (char === "." || char === "!") {
      const nextSentence = /\s+(?=[A-Z])/y;
      nextSentence.lastIndex = i + 1;
      if (
        nextSentence.test(source) &&
        !ABBREVIATION_END.test(source.slice(Math.max(0, i - 4), i + 1))
      ) {
        start = nextSentence.lastIndex;
      }
    }
  }
  return source;
}

/** A task realized through a project links to its page; the nav calls it a project. */
function ProjectLink({
  task,
  project,
}: {
  task: GlobalTask;
  project: { id: string; name: string };
}) {
  const navigate = useNavigate();
  return (
    <button
      type="button"
      data-testid={`task-row-task-project-${task.id}`}
      // Starts with the visible words so speech input can say them (WCAG 2.5.3).
      aria-label={`Project · Open: ${project.name}`}
      title={project.name}
      className="shrink-0 text-sm text-muted-foreground hover:text-foreground hover:underline"
      onClick={(event) => {
        // The row opens the task; this opens its project instead.
        event.stopPropagation();
        navigate(projectHomePath(project.name, project.id));
      }}
      onKeyDown={(event) => event.stopPropagation()}
    >
      Project · Open →
    </button>
  );
}

function askQuestion(asked: GlobalTask, viewerId: string | null): string {
  // Only the question itself: the rest of the ask, and its "Waiting: … Meanwhile: …", stay
  // in the task.
  return questionSentence(
    splitAskContext(
      questionForViewer(
        asked.ask?.question ?? approvalWait(asked) ?? asked.needs_human ?? "Waiting on you",
        viewerId,
      ),
    ).question,
  );
}

/** Whether *value* has changed since *open* turned on. */
function useChangedWhileOpen(value: string | null, open: boolean): boolean {
  const [opened, setOpened] = useState(value);
  if (!open && opened !== value) setOpened(value);
  return open && opened !== value;
}

/**
 * Says a question was reworded under an open reply. The live question is always the one
 * shown, since it's the one an answer goes to; this tells the reader to read it again.
 */
function QuestionChanged({ testId }: { testId: string }) {
  return (
    <p role="status" className="text-sm text-status-yellow" data-testid={testId}>
      This question changed while you had it open.
    </p>
  );
}

/**
 * One open question in an unfolded row: its whole text and its answers. Keyed by the ticket
 * that asks it, it keeps its place and its draft as others come and go.
 */
function AskItem({
  asked,
  viewerId,
  showQuestion,
  open,
}: {
  asked: GlobalTask;
  viewerId: string | null;
  showQuestion: boolean;
  open: boolean;
}) {
  const question = askQuestion(asked, viewerId);
  const changed = useChangedWhileOpen(question, open);
  return (
    <div className="flex flex-col gap-2">
      {changed && <QuestionChanged testId={`task-ask-question-changed-${askKey(asked)}`} />}
      {showQuestion && (
        // A div, not a span: the question's markdown can hold lists and code blocks.
        <div
          className="min-w-0 text-ui wrap-anywhere text-foreground"
          data-testid={`task-ask-question-${askKey(asked)}`}
        >
          <FilePathAwareMessageResponse mode="static">{question}</FilePathAwareMessageResponse>
        </div>
      )}
      <AnswerInPlace task={asked} />
    </div>
  );
}

function rowState(task: GlobalTask, needsYou: boolean): RowState {
  if (task.state === "done") return task.canceled ? "canceled" : "done";
  if (needsYou) return "needs-you";
  return isNotStarted(task) ? "to-do" : "in-progress";
}

/** What a row's hover says about it: the latest update and who's on it, never on the row. */
function rowHover(
  task: GlobalTask,
  viewerId: string | null,
  requester: string | null,
  extra: string | null,
): string {
  const update =
    handOffStatus(task) ??
    (task.stuck && task.stuck_reason
      ? task.stuck_reason
      : task.latest_update &&
        !isBoardBookkeeping(task.latest_update, task.stage.name) &&
        plainBrief(
          briefForViewer(currentBriefWording(task.latest_update), viewerId, {
            address: task.ask != null,
          }),
          { cut: latestUpdateMayBeCut(task.latest_update) },
        ));
  return [
    task.paused === "budget" && PAUSED_BUDGET_REASON,
    update,
    task.via && `via ${task.via}`,
    hasProject(task) && task.project_name,
    requester && `requested by ${requester}`,
    extra,
  ]
    .filter((part): part is string => Boolean(part))
    .join(" · ");
}

/**
 * A running task's state icon: the app's spinner in the In progress blue. Its step is the hover
 * and the name; with no step it reads as the board's own "Working".
 */
function RunningTaskIcon({ id, step }: { id: string; step: string | null }) {
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <span
            role="img"
            aria-label={step ? `Working now: ${step}` : "Working now"}
            // An empty title keeps the row's own title from showing beside this step's hover.
            title=""
            className="flex size-[15px] shrink-0 items-center justify-center"
            data-testid={`task-row-working-${id}`}
          >
            <RunningDot className="size-[15px] text-status-blue" />
          </span>
        </TooltipTrigger>
        <TooltipContent>{step ?? "Working"}</TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

/** A small gray chip, for the category cell and the title's flags. */
const CHIP_CLASS =
  "max-w-full truncate rounded-full border border-border px-[7px] text-sm leading-[18px] text-muted-foreground";

export function TaskRow({
  task,
  lit = false,
  onOpen,
  context = NO_ROW_CONTEXT,
  leading = null,
  titleAfter = null,
  depth = 0,
}: {
  task: GlobalTask;
  lit?: boolean;
  onOpen: (task: GlobalTask) => void;
  context?: TaskRowContext;
  /** Sits in the row's left margin beside the state icon, such as a sub-task arrow. */
  leading?: ReactNode;
  /** Follows the title and is never cut off by its "…", such as a sub-task count. */
  titleAfter?: ReactNode;
  /** How many levels down a sub-task row is; each indents it, the right columns stay put. */
  depth?: number;
}) {
  const { viewerId = null, requesterOf, extraOf, recoveryOf } = context;
  // A stall waits on the requester: its question, and its answers, are the row's.
  const recovery = task.state === "done" ? null : (recoveryOf?.(task) ?? null);
  // Each question is answered on the ticket that asks it: the task, or one of its sub-tasks.
  const asks = task.needs_you && !recovery ? taskAsks(task) : [];
  const needsYou = recovery != null || asks.length > 0;
  // A done task's leftover turn isn't work anyone waits on, and a prompt is waiting on you.
  // The server settles whether a task spins: a task waiting on a person or stuck doesn't.
  const working = task.spinning === true;
  // The step is the live worker's; a task that spins without one has none to show.
  const step = task.running === true ? task.step?.trim() || null : null;
  const [open, setOpen] = useState(false);
  // Close once the asks clear, so a later ask on this row doesn't open by itself.
  if (!needsYou && open) setOpen(false);
  const replyOpen = open && needsYou;
  // Always the live question: what's shown is what an answer goes to.
  // The row always says what's asked: the first question, then how many more.
  const question = recovery
    ? recovery.question
    : asks.length
      ? askQuestion(asks[0], viewerId)
      : null;
  const moreQuestions = recovery ? 0 : Math.max(asks.length - 1, 0);
  const recoveryChanged = useChangedWhileOpen(recovery?.question ?? null, replyOpen);
  const overdue = isOverdue(task);
  const state = rowState(task, needsYou);
  const agent = currentAgentOf(task);
  const moved = task.last_moved_at ?? task.updated_at;
  const hover = rowHover(task, viewerId, requesterOf?.(task) ?? null, extraOf?.(task) ?? null);
  const source = taskSource(task);
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  return (
    // A click anywhere on the row opens the task; for the keyboard and screen readers the title
    // is the opener, so the row's own controls aren't nested inside a button.
    <div
      data-testid={`global-task-${task.id}`}
      data-lit={lit || undefined}
      data-open={replyOpen || undefined}
      className={cn(
        "group/task-row flex min-w-0 cursor-pointer flex-col gap-[3px] border-b border-border-weak py-[9px] pr-2.5 transition-colors duration-700 hover:bg-muted",
        // The slow fade is for a lit row's highlight; opening shades the row at once.
        replyOpen && "bg-muted duration-150",
        lit && "bg-amber-100/70 dark:bg-amber-900/30",
        // The opener's focus ring is drawn around the whole row, as it was on the row itself.
        "has-[[data-task-opener]:focus-visible]:outline-2 has-[[data-task-opener]:focus-visible]:outline-offset-2 has-[[data-task-opener]:focus-visible]:outline-ring",
      )}
      style={{ paddingLeft: ROW_INDENT_PX + depth * SUBTASK_INDENT_PX }}
      title={hover || undefined}
      onClick={() => onOpen(task)}
    >
      <div className={cn("relative", TASK_ROW_GRID)} data-testid={`task-row-line-${task.id}`}>
        {leading != null && (
          <span
            // Placed in the state icon's cell, so a wrapped phone row centers it on that icon's
            // line rather than on the whole row.
            className="absolute top-1/2 -left-[22px] col-start-1 col-end-2 row-start-1 row-end-2 flex size-[18px] -translate-y-1/2 items-center justify-center"
            onClick={stop}
            onKeyDown={stop}
          >
            {leading}
          </span>
        )}
        {working ? <RunningTaskIcon id={task.id} step={step} /> : <TaskStateIcon state={state} />}
        <span
          className="flex min-w-0 items-center gap-1.5 @max-[640px]:items-baseline"
          data-testid={`task-row-title-${task.id}`}
        >
          {/* Its click bubbles to the row, which opens the task; Enter and Space are native. */}
          <button
            type="button"
            data-task-opener=""
            className="flex min-w-0 cursor-pointer text-left focus-visible:outline-none"
          >
            <span
              className={cn(
                "min-w-0 text-ui font-medium",
                // Unfolded, or in a narrow list, the whole title shows.
                replyOpen
                  ? "wrap-anywhere"
                  : "truncate @max-[640px]:whitespace-normal @max-[640px]:wrap-anywhere",
                state === "done" || state === "canceled"
                  ? "font-normal text-muted-foreground"
                  : "text-foreground",
              )}
              data-testid={`task-row-title-text-${task.id}`}
            >
              {task.title}
            </span>
          </button>
          {titleAfter != null && <span className="flex shrink-0 items-center">{titleAfter}</span>}
          {task.task_project && <ProjectLink task={task} project={task.task_project} />}
          <UrgentMark priority={task.priority} />
          {overdue && (
            <span
              className={cn(CHIP_CLASS, "shrink-0")}
              data-testid={`task-row-overdue-${task.id}`}
            >
              Overdue
            </span>
          )}
        </span>
        <span className="contents @max-[640px]:col-start-2 @max-[640px]:flex @max-[640px]:items-center @max-[640px]:gap-2">
          <span
            className="flex min-w-0 @max-[640px]:shrink-0 @max-[640px]:empty:hidden"
            data-testid={`task-row-category-${task.id}`}
          >
            {task.category && (
              <span className={CHIP_CLASS} title={task.category}>
                {task.category}
              </span>
            )}
          </span>
          <span
            // Kept when empty, so the agents line up; a narrow row's second line drops it.
            className="flex size-[18px] items-center justify-center @max-[640px]:empty:hidden"
            data-testid={`task-row-source-cell-${task.id}`}
          >
            {task.source && (
              <TaskSourceMark taskId={task.id} source={task.source} viewerId={viewerId} />
            )}
          </span>
          <span
            // On a narrow list's second line an empty cell takes no room.
            className="flex size-[18px] items-center justify-center @max-[640px]:empty:hidden"
            title={agent.name ?? undefined}
            data-testid={`task-row-agent-${task.id}`}
          >
            {agent.name && (
              <AgentMark icon={agent.icon} builtin={agent.builtin} className="size-[15px]" />
            )}
          </span>
          <span
            // A shaded row darkens its time as it does the title, so it stays at 4.5:1.
            className="text-right text-sm whitespace-nowrap text-muted-foreground tabular-nums group-hover/task-row:text-foreground group-data-open/task-row:text-foreground"
            title={formatWhenFull(moved) || undefined}
            data-testid={`task-row-when-${task.id}`}
          >
            {formatWhen(moved)}
            {moreQuestions > 0 && !replyOpen && (
              // A narrow row gives the question the full width; the count joins the date.
              <span
                className="hidden @max-[640px]:inline"
                data-testid={`task-row-more-questions-meta-${task.id}`}
              >
                {" · "}+{moreQuestions} more
              </span>
            )}
          </span>
        </span>
      </div>
      {question != null && (
        <div
          // Under the start of the title: past the icon and the column gap. Reply sits on the
          // question's first line, so it stays put when an open row wraps the question.
          className="ml-[25px] flex min-w-0 items-start gap-2 @max-[640px]:flex-col"
          data-testid={`task-row-subtitle-${task.id}`}
        >
          <span className="flex min-w-0 items-baseline gap-2">
            {/* A div: the question's Markdown renders block elements. */}
            <div
              onClick={stopFromControl}
              onKeyDown={stopFromControl}
              className={cn(
                // The question is why the row needs you, so it reads like the title.
                "min-w-0 text-ui text-foreground",
                replyOpen
                  ? "whitespace-normal wrap-anywhere"
                  : "truncate @max-[640px]:whitespace-normal @max-[640px]:wrap-anywhere",
              )}
              title={question}
              data-testid={`task-row-question-${task.id}`}
            >
              {/* Closed, the question is one line of inline text; open, it reads as in chat. */}
              <FilePathAwareMessageResponse
                // Keyed by the text: a reworded question shows at once, not after the stream throttle.
                key={question}
                mode="static"
                inline={!replyOpen}
                // The renderer wraps by default; closed, the row stays on one line.
                className={
                  replyOpen
                    ? undefined
                    : // A narrow row wraps, up to three lines: Reply opens the rest.
                      "truncate whitespace-nowrap @max-[640px]:line-clamp-3 @max-[640px]:whitespace-normal"
                }
              >
                {question}
              </FilePathAwareMessageResponse>
            </div>
            {moreQuestions > 0 && !replyOpen && (
              <span
                className="shrink-0 text-sm whitespace-nowrap text-muted-foreground tabular-nums group-hover/task-row:text-foreground group-data-open/task-row:text-foreground @max-[640px]:hidden"
                data-testid={`task-row-more-questions-${task.id}`}
              >
                +{moreQuestions} more
              </span>
            )}
          </span>
          <Button
            size="xs"
            className={cn(
              // The theme's link pink, not its primary: white on primary is under 4.5:1.
              "mobile-hit-area -mt-px ml-auto shrink-0 @max-[640px]:mt-0 @max-[640px]:ml-0 bg-link text-primary-foreground hover:bg-link/90",
              // Pressed for as long as the reply is open.
              replyOpen && "translate-y-px bg-link ring-2 ring-link/30",
            )}
            aria-expanded={replyOpen}
            componentId="global-tasks.reply-open"
            data-testid={`task-row-reply-${task.id}`}
            onClick={(event) => {
              event.stopPropagation();
              setOpen(!replyOpen);
            }}
            onKeyDown={stop}
          >
            Reply
          </Button>
        </div>
      )}
      {source != null && (
        <div
          className="ml-[25px] flex min-w-0 items-baseline gap-2 text-sm text-muted-foreground"
          data-testid={`task-row-source-${task.id}`}
        >
          {source.trigger && (
            <span className="min-w-0 truncate" data-testid={`task-row-trigger-${task.id}`}>
              {source.trigger}
            </span>
          )}
          {source.url && (
            <a
              href={source.url}
              target="_blank"
              rel="noopener noreferrer"
              onClick={stop}
              onKeyDown={stop}
              className="shrink-0 text-link underline-offset-2 hover:underline"
              data-testid={`task-row-source-link-${task.id}`}
            >
              Source
            </a>
          )}
        </div>
      )}
      {replyOpen && (
        <div
          className="mt-2 mb-0.5 ml-[25px] flex cursor-default flex-col gap-3"
          data-testid={`task-row-reply-panel-${task.id}`}
          onClick={stop}
          onKeyDown={stop}
        >
          {recovery && recoveryChanged && (
            <QuestionChanged testId={`task-row-question-changed-${task.id}`} />
          )}
          {recovery ? (
            <RecoveryAnswers key={recoveryAskKey(recovery)} taskId={task.id} ask={recovery} />
          ) : (
            asks.map((asked, index) => (
              <AskItem
                key={askKey(asked)}
                asked={asked}
                viewerId={viewerId}
                // The first question is the row's own line; the rest are listed above their answers.
                showQuestion={index > 0}
                open={replyOpen}
              />
            ))
          )}
        </div>
      )}
    </div>
  );
}
