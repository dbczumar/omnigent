import { useQuery } from "@tanstack/react-query";
import { ChevronDownIcon, ChevronRightIcon } from "lucide-react";
import { type ReactNode, useCallback, useEffect, useMemo, useState } from "react";

import { RunningDot } from "@/components/RunningDot";
import { UrgentMark } from "@/components/TicketPriority";
import { useWorkingTasks } from "@/hooks/useOmniAgentsWorking";
import {
  approvalWait,
  askKey,
  type GlobalTask,
  type RecoveryAsk,
  globalTaskKeys,
  handOffStatus,
  listTasks,
  PAUSED_BUDGET_LABEL,
  taskAsks,
  type TaskListScope,
} from "@/lib/globalTasksApi";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { AnswerInPlace } from "@/pages/globalTasks/AnswerInPlace";
import {
  type GroupBy,
  hasProject,
  isOverdue,
  recoveryKey,
  type TaskGroups,
} from "@/pages/globalTasks/taskGrouping";
import { RecoveryAnswers, recoveryAskKey } from "@/pages/globalTasks/RecoveryAnswers";
import {
  briefForViewer,
  questionForViewer,
  splitAskContext,
} from "@/projectHome/factoryTicketLabels";
import { projectHomePath } from "@/projectHome/projectHomeNavigation";
import { currentBriefWording } from "@/shell/agentTasks/taskBriefWording";
import { listedTaskState } from "@/shell/agentTasks/taskState";

/** Refetch often enough that a new question shows up while the list is open. */
const TASK_LIST_REFETCH_MS = 30_000;

/** The one query behind every task list: the Tasks page, an agent's Tasks tab, a project page. */
export function useTaskList(scope: TaskListScope | null) {
  return useQuery({
    queryKey: globalTaskKeys.scope(scope ?? { doneDays: 0, project: "" }),
    queryFn: ({ signal }) => listTasks(scope as TaskListScope, signal),
    enabled: scope != null,
    refetchInterval: TASK_LIST_REFETCH_MS,
  });
}

export function doneHeading(days: number): string {
  if (days === 1) return "Done today";
  if (days === 7) return "Done this week";
  return `Done in the past ${days} days`;
}

function formatUpdated(updatedAt: number): string | null {
  // updated_at is in seconds.
  const parsed = new Date(updatedAt * 1000);
  if (!updatedAt || Number.isNaN(parsed.getTime())) return null;
  return parsed.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function formatTarget(date: string | null): string | null {
  if (!date) return null;
  const parsed = new Date(`${date}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return date;
  return parsed.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

/** Per-row additions a host passes in, so every list renders the same row. */
export interface TaskRowContext {
  viewerId?: string | null;
  /** Who asked for the task, when the list mixes requesters. */
  requesterOf?: (task: GlobalTask) => string | null;
  /** Extra text at the end of the row's gray line, such as an agent's task cost. */
  extraOf?: (task: GlobalTask) => ReactNode;
  /** The agent whose list this is: its rows don't name it again. */
  listAgentId?: string | null;
  /** Whether a worker on the task has a turn running; the list reads it for its rows. */
  workingOf?: (task: GlobalTask) => boolean;
  /** The question a stalled task is answered through; the list reads it for its rows. */
  recoveryOf?: (task: GlobalTask) => RecoveryAsk | null;
}

const NO_ROW_CONTEXT: TaskRowContext = {};

/**
 * Grouped tasks, as every task list shows them: Needs you on top, then the active groups,
 * then Done folded away. The rows lay out by the list's own width, not the screen's, so a
 * side panel gets the same compact rows a phone does.
 */
export function TaskList({
  groups,
  doneDays,
  lit = null,
  needsYouLead = null,
  onOpen,
  context: hostContext = NO_ROW_CONTEXT,
  doneFold,
}: {
  groups: TaskGroups;
  /** How the groups were made; every section heads the same way whatever it is. */
  grouping: GroupBy;
  doneDays: number;
  /** Other things waiting on the viewer, such as tool approvals, shown first under Needs you. */
  needsYouLead?: { count: number; content: ReactNode } | null;
  /** The row to light up, as a just-filed task. */
  lit?: string | null;
  onOpen: (task: GlobalTask) => void;
  context?: TaskRowContext;
  /** Whether Done is unfolded, for a host that needs to know; the list keeps it otherwise. */
  doneFold?: { open: boolean; onOpenChange: (open: boolean) => void };
}) {
  const taskWorking = useWorkingTasks();
  const context = useMemo(
    () => ({
      ...hostContext,
      workingOf: (task: GlobalTask) => taskWorking(task.project_id, task.id),
      recoveryOf: (task: GlobalTask) => groups.recoveries.get(recoveryKey(task)) ?? null,
    }),
    [hostContext, taskWorking, groups.recoveries],
  );
  const [ownDoneOpen, setOwnDoneOpen] = useState(false);
  const { open: doneOpen, onOpenChange: setDoneOpen } = doneFold ?? {
    open: ownDoneOpen,
    onOpenChange: setOwnDoneOpen,
  };
  // Canceled tasks fold in with Done but weren't done, so the count leaves them out.
  const doneCount = groups.done.filter((task) => !task.canceled).length;
  return (
    <div className="@container flex flex-col gap-6" data-testid="global-tasks-list">
      {(groups.needsYou.length > 0 || needsYouLead != null) && (
        <TaskGroup
          id="needs-you"
          title="Needs you"
          tasks={groups.needsYou}
          lead={needsYouLead}
          lit={lit}
          onOpen={onOpen}
          context={context}
        />
      )}
      {groups.active.map((group) => (
        <TaskGroup
          key={group.key}
          id={`group-${group.key}`}
          title={group.title}
          tasks={group.tasks}
          lit={lit}
          onOpen={onOpen}
          context={context}
        />
      ))}
      {groups.done.length > 0 && (
        <section data-testid="global-tasks-done">
          <button
            type="button"
            className="mb-3 flex items-center gap-2 text-base font-semibold hover:text-foreground/80"
            aria-expanded={doneOpen}
            aria-label={`${doneHeading(doneDays)}, ${doneCount}`}
            onClick={() => setDoneOpen(!doneOpen)}
          >
            {doneHeading(doneDays)}
            <span className="font-normal text-muted-foreground">{doneCount}</span>
            {doneOpen ? (
              <ChevronDownIcon className="size-4 text-muted-foreground" />
            ) : (
              <ChevronRightIcon className="size-4 text-muted-foreground" />
            )}
          </button>
          {doneOpen && (
            <div className="flex flex-col gap-2">
              {groups.done.map((task) => (
                <TaskRow key={task.id} task={task} onOpen={onOpen} context={context} />
              ))}
            </div>
          )}
        </section>
      )}
    </div>
  );
}

function TaskGroup({
  id,
  title,
  tasks,
  lead = null,
  lit,
  onOpen,
  context,
}: {
  id: string;
  title: string;
  tasks: GlobalTask[];
  lead?: { count: number; content: ReactNode } | null;
  lit: string | null;
  onOpen: (task: GlobalTask) => void;
  context: TaskRowContext;
}) {
  return (
    <section data-testid={`global-tasks-${id}`}>
      <h2 className="mb-3 flex items-center gap-2 text-base font-semibold">
        {title}
        <span className="font-normal text-muted-foreground">
          {tasks.length + (lead?.count ?? 0)}
        </span>
      </h2>
      <div className="flex flex-col gap-2">
        {lead?.content}
        {tasks.map((task) => (
          <TaskRow
            key={task.id}
            task={task}
            lit={task.id === lit}
            onOpen={onOpen}
            context={context}
          />
        ))}
      </div>
    </section>
  );
}

/** The automation row's status pill; pink only for what's waiting on the viewer. */
const PILL_CLASS = "shrink-0 whitespace-nowrap rounded-full px-1.5 py-0.5 text-[10px] font-medium";
const MUTED_PILL_CLASS = "bg-muted text-muted-foreground";
const NEEDS_YOU_PILL_CLASS = "bg-pink-50 text-pink-700 dark:bg-pink-950/40 dark:text-pink-300";

/** An ask's question alone: the sentence that asks it, without the lead-up or what follows. */
export function shortQuestion(text: string): string {
  const flat = text.replace(/\s+/g, " ").trim();
  // Inside code, "?" and "." belong to the code, not the sentence.
  let ticks = 0;
  let start = 0;
  for (let i = 0; i < flat.length; i += 1) {
    const char = flat[i];
    if (char === "`") {
      ticks += 1;
      continue;
    }
    if (ticks % 2 === 1) continue;
    const next = flat[i + 1];
    // A "?" mid-word, as in a URL's query, doesn't end the question.
    if (char === "?" && (next === undefined || /[\s)"'\]]/.test(next))) {
      return flat.slice(start, i + 1).trim();
    }
    if (
      (char === "." || char === "!") &&
      next === " " &&
      /[A-Z]/.test(flat[i + 2] ?? "") &&
      !ABBREVIATION_END.test(flat.slice(Math.max(0, i - 4), i + 1))
    ) {
      start = i + 2;
    }
  }
  return flat;
}

// "e.g. Lodash" or "vs. Yarn" doesn't end a sentence.
const ABBREVIATION_END = /(\b[a-z]\.[a-z]\.|\b(?:etc|vs|cf|approx)\.)$/i;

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
      className="shrink-0 font-medium text-foreground hover:underline"
      onClick={(event) => {
        // The row opens the task; this opens its project instead.
        event.stopPropagation();
        navigate(projectHomePath(project.name, project.id));
      }}
      onKeyDown={(event) => event.stopPropagation()}
    >
      ▦ Project · Open →
    </button>
  );
}

function askQuestion(asked: GlobalTask, viewerId: string | null): string {
  // Only the question itself: the rest of the ask, and its "Waiting: … Meanwhile: …", stay
  // in the task.
  return shortQuestion(
    splitAskContext(
      questionForViewer(
        asked.ask?.question ?? approvalWait(asked) ?? asked.needs_human ?? "Waiting on you",
        viewerId,
      ),
    ).question,
  );
}

/** *value*, except that it keeps what it was while *held*. */
function useHeldWhile<T>(value: T, held: boolean): T {
  const [kept, setKept] = useState(value);
  if (!held && kept !== value) setKept(value);
  return held ? kept : value;
}

function AskItem({
  asked,
  viewerId,
  showQuestion,
  onOpenTask,
  onHold,
}: {
  asked: GlobalTask;
  viewerId: string | null;
  showQuestion: boolean;
  onOpenTask: () => void;
  /** Told the question this item holds while its reply is open, and null once it isn't. */
  onHold: (key: string, question: string | null) => void;
}) {
  const key = askKey(asked);
  const [replying, setReplying] = useState(false);
  const question = useHeldWhile(askQuestion(asked, viewerId), replying);
  useEffect(() => onHold(key, replying ? question : null), [key, replying, question, onHold]);
  // A question answered elsewhere leaves with its reply, which no longer holds anything.
  useEffect(() => () => onHold(key, null), [key, onHold]);
  return (
    <>
      {showQuestion && (
        <span
          className="line-clamp-2 min-w-0 text-ui break-words text-muted-foreground/80"
          data-testid={`task-ask-question-${askKey(asked)}`}
        >
          {question}
        </span>
      )}
      <AnswerInPlace task={asked} onOpenTask={onOpenTask} onReplyingChange={setReplying} />
    </>
  );
}

export function TaskRow({
  task,
  lit = false,
  onOpen,
  context = NO_ROW_CONTEXT,
}: {
  task: GlobalTask;
  lit?: boolean;
  onOpen: (task: GlobalTask) => void;
  context?: TaskRowContext;
}) {
  const {
    viewerId = null,
    requesterOf,
    extraOf,
    listAgentId = null,
    workingOf,
    recoveryOf,
  } = context;
  // A stall waits on the requester: its question, and its answers, are the row's.
  const recovery = task.state === "done" ? null : (recoveryOf?.(task) ?? null);
  const needsYou = task.needs_you || recovery != null;
  // A done task's leftover turn isn't work anyone waits on, and a prompt is waiting on you.
  const working = task.state !== "done" && !needsYou && (workingOf?.(task) ?? false);
  // Each question is answered on the ticket that asks it: the task, or one of its sub-tasks.
  const asks = task.needs_you && !recovery ? taskAsks(task) : [];
  // Each open reply's question, by the ticket that asks it. Kept per question, so another
  // question coming or going can't release it.
  const [heldQuestions, setHeldQuestions] = useState<ReadonlyMap<string, string>>(new Map());
  const holdQuestion = useCallback((key: string, held: string | null) => {
    setHeldQuestions((prev) => {
      if (held == null ? !prev.has(key) : prev.get(key) === held) return prev;
      const next = new Map(prev);
      if (held == null) next.delete(key);
      else next.set(key, held);
      return next;
    });
  }, []);
  // One question shows on the row's gray line, and holds still while a reply to it is open.
  const single =
    asks.length === 1
      ? (heldQuestions.get(askKey(asks[0])) ?? askQuestion(asks[0], viewerId))
      : null;
  const question = recovery
    ? recovery.question
    : asks.length > 1
      ? `${asks.length} questions`
      : asks.length === 1
        ? single
        : null;
  // An older server's reason for a stall says more than the last update did.
  const update =
    question ??
    handOffStatus(task) ??
    (task.stuck && task.stuck_reason
      ? task.stuck_reason
      : task.latest_update &&
        briefForViewer(currentBriefWording(task.latest_update), viewerId, {
          address: task.ask != null,
        }));
  const overdue = isOverdue(task);
  const state = listedTaskState({ ...task, needs_you: needsYou });
  // In progress is every open row's default, so only the other states get a pill.
  const pill = state === "In progress" ? null : state;
  const target = formatTarget(task.target_date);
  // A task without a target date shows when it last moved.
  const date = target ?? formatUpdated(task.updated_at);
  // The list's own agent, or the agent already named as the one doing it, isn't repeated.
  const owner = task.agent ?? task.project_name;
  const onListAgent =
    listAgentId != null &&
    (task.agent_id ? task.agent_id === listAgentId : task.project_id === listAgentId);
  const shownOwner = owner && !onListAgent && owner !== task.via ? owner : null;
  // A project task names its project too, so same-titled tasks from two projects differ.
  const project =
    hasProject(task) && task.project_name !== shownOwner && !onListAgent ? task.project_name : null;
  // One gray line: the question alone, or what's happening, who, and when. The rest
  // (sub-tasks, progress, the task's own project) is on the task.
  const requester = requesterOf?.(task) ?? null;
  const line = question
    ? [question]
    : [
        update,
        shownOwner,
        task.via && `via ${task.via}`,
        project,
        requester && `requested by ${requester}`,
        date,
      ].filter((part): part is string => Boolean(part));
  const extra = question ? null : (extraOf?.(task) ?? null);
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid={`global-task-${task.id}`}
      data-lit={lit || undefined}
      className={cn(
        "flex min-w-0 cursor-pointer flex-col gap-0.5 rounded-xl border border-border bg-card px-4 py-3 transition-colors duration-700 hover:bg-muted/40",
        lit && "bg-amber-100/70 dark:bg-amber-900/30",
      )}
      onClick={() => onOpen(task)}
      onKeyDown={(event) => {
        if (event.key === "Enter") onOpen(task);
      }}
    >
      <div className="flex min-w-0 items-start gap-2 @2xl:items-center">
        <span
          // Two lines in a narrow list, where a one-line cut hides most titles.
          className="line-clamp-2 min-w-0 text-[15px] font-semibold break-words @2xl:line-clamp-none @2xl:truncate"
          data-testid={`task-row-title-${task.id}`}
        >
          {task.title}
        </span>
        {working && (
          <span
            role="img"
            aria-label="Working"
            className="flex h-5 shrink-0 items-center"
            data-testid={`task-row-working-${task.id}`}
          >
            <RunningDot className="size-3.5" />
          </span>
        )}
        <UrgentMark priority={task.priority} />
        {task.category && (
          <span
            className={cn(PILL_CLASS, MUTED_PILL_CLASS, "max-w-40 truncate")}
            title={task.category}
            data-testid={`task-row-category-${task.id}`}
          >
            {task.category}
          </span>
        )}
        <span className="contents" data-testid={`task-row-flags-${task.id}`}>
          {pill && (
            <span
              className={cn(PILL_CLASS, needsYou ? NEEDS_YOU_PILL_CLASS : MUTED_PILL_CLASS)}
              data-testid={`task-row-state-${task.id}`}
            >
              {pill}
            </span>
          )}
          {task.paused === "budget" && (
            <span
              className={cn(PILL_CLASS, MUTED_PILL_CLASS)}
              data-testid={`task-row-paused-${task.id}`}
            >
              {PAUSED_BUDGET_LABEL}
            </span>
          )}
          {overdue && (
            <span
              className={cn(PILL_CLASS, MUTED_PILL_CLASS)}
              data-testid={`task-row-overdue-${task.id}`}
            >
              Overdue
            </span>
          )}
        </span>
      </div>
      {(line.length > 0 || extra != null || (task.task_project != null && !question)) && (
        <div
          className="flex min-w-0 items-center gap-1.5 text-ui text-muted-foreground/80"
          data-testid={`task-row-subtitle-${task.id}`}
        >
          <span
            // What's waiting on the viewer wraps rather than being cut off on a wide list.
            className={cn(
              "line-clamp-2 min-w-0 break-words",
              !question && "@2xl:line-clamp-none @2xl:truncate",
            )}
            title={line.join(" · ")}
          >
            {line.join(" · ")}
          </span>
          {task.task_project && !question && (
            <ProjectLink task={task} project={task.task_project} />
          )}
          {extra != null && (
            <span className="shrink-0" data-testid={`task-row-extra-${task.id}`}>
              {line.length > 0 && <span aria-hidden="true">· </span>}
              {extra}
            </span>
          )}
        </div>
      )}
      {recovery && (
        <RecoveryAnswers key={recoveryAskKey(recovery)} taskId={task.id} ask={recovery} />
      )}
      {/* Each question keeps its place, keyed by the ticket that asks it, so a reply
          stays with the question it was opened on as the others come and go. */}
      {asks.map((asked) => (
        <AskItem
          key={askKey(asked)}
          asked={asked}
          viewerId={viewerId}
          showQuestion={asks.length > 1}
          onOpenTask={() => onOpen(task)}
          onHold={holdQuestion}
        />
      ))}
    </div>
  );
}
