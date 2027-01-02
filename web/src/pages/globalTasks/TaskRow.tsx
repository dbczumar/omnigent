import { TargetIcon } from "lucide-react";
import { type ReactNode, useState } from "react";

import { FilePathAwareMessageResponse } from "@/components/blocks/ChatMarkdown";
import { RunningDot } from "@/components/RunningDot";
import { UrgentMark } from "@/components/TicketPriority";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { useWordClamp } from "@/hooks/useWordClamp";
import {
  approvalWait,
  askKey,
  type GlobalTask,
  type RecoveryAsk,
  handOffStatus,
  isBoardBookkeeping,
  isNotStarted,
  PAUSED_BUDGET_REASON,
  taskAsks,
} from "@/lib/globalTasksApi";
import { useNavigate } from "@/lib/routing";
import { ABBREVIATION_END } from "@/lib/sentences";
import { cn } from "@/lib/utils";
import { AgentMark } from "@/pages/globalTasks/AgentMark";
import { AnswerInPlace } from "@/pages/globalTasks/AnswerInPlace";
import { RecoveryAnswers, recoveryAskKey } from "@/pages/globalTasks/RecoveryAnswers";
import { TaskRowMenu } from "@/pages/globalTasks/TaskRowMenu";
import { TaskSourceMark } from "@/pages/globalTasks/TaskSourceMark";
import { type RowState, TaskStateIcon } from "@/pages/globalTasks/TaskStateIcon";
import { currentAgentOf } from "@/pages/globalTasks/taskAgent";
import { hasProject, isOverdue } from "@/pages/globalTasks/taskGrouping";
import {
  briefForViewer,
  latestUpdateMayBeCut,
  plainBrief,
  questionForViewer,
  splitAskContext,
} from "@/pages/globalTasks/taskLabels";
import { rowSourceOf } from "@/pages/globalTasks/taskSource";
import { formatWhen, formatWhenFull } from "@/pages/globalTasks/taskWhen";
import { projectHomePath } from "@/projectHome/projectHomeNavigation";
import { currentBriefWording } from "@/shell/agentTasks/taskBriefWording";

export interface TaskRowContext {
  viewerId?: string | null;
  /** Who asked for the task, when the list mixes requesters. */
  requesterOf?: (task: GlobalTask) => string | null;
  /** More about the task for the row's hover, such as an agent's task cost. */
  extraOf?: (task: GlobalTask) => string | null;
  /** The question a stalled task is answered through; the list reads it for its rows. */
  recoveryOf?: (task: GlobalTask) => RecoveryAsk | null;
}

export const NO_ROW_CONTEXT: TaskRowContext = {};

/**
 * Every task row's columns, as in Linear's issue rows: state icon, title (the only one that
 * stretches), category, source, agent, date and the ⋯ menu. Source, agent, date and the menu
 * keep fixed widths at the right edge, so they line up on every row; the category takes only its
 * chip's width, up to 132px, and gives the rest to the title. A narrow list moves category,
 * source, agent, date and the menu to a second line under the title.
 */
export const TASK_ROW_GRID =
  "grid grid-cols-[15px_minmax(0,1fr)_fit-content(132px)_18px_18px_58px_24px] items-center gap-x-2.5 @max-[640px]:grid-cols-[15px_minmax(0,1fr)] @max-[640px]:gap-y-1";

/** Left padding of a top-level row: room for a sub-task arrow beside the state icon. */
const ROW_INDENT_PX = 28;
/** Each sub-task level's extra indent. */
export const SUBTASK_INDENT_PX = 22;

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
        !isBoardBookkeeping(task.latest_update, task.stage?.name ?? "") &&
        plainBrief(
          briefForViewer(currentBriefWording(task.latest_update), viewerId, {
            address: task.ask != null,
          }),
          { cut: latestUpdateMayBeCut(task.latest_update) },
        ));
  return [
    ((task.paused && task.pause_reason === "budget") || task.lifecycle_state === "paused_budget") &&
      PAUSED_BUDGET_REASON,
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
  const [moveError, setMoveError] = useState<string | null>(null);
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
  const clampedQuestion = useWordClamp<HTMLDivElement>(question ?? "", {
    enabled: question != null && !replyOpen,
    // The renderer's root carries the clamp; its wrapper takes no box of its own.
    measure: (host) => host.querySelector<HTMLElement>(".truncate"),
  });
  const recoveryChanged = useChangedWhileOpen(recovery?.question ?? null, replyOpen);
  const overdue = isOverdue(task);
  const state = rowState(task, needsYou);
  const agent = currentAgentOf(task);
  const moved = task.last_moved_at ?? task.updated_at;
  const hover = rowHover(task, viewerId, requesterOf?.(task) ?? null, extraOf?.(task) ?? null);
  const source = rowSourceOf(task);
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  return (
    // A click anywhere on the row opens the task; for the keyboard and screen readers the title
    // is the opener, so the row's own controls aren't nested inside a button.
    <div
      data-testid={`global-task-${task.id}`}
      data-lit={lit || undefined}
      data-open={replyOpen || undefined}
      className={cn(
        "group/task-row flex min-w-0 cursor-pointer flex-col gap-1 border-b border-border-weak py-3 pr-2.5 transition-colors duration-700 hover:bg-muted",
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
          className="flex min-w-0 items-center gap-1.5 @max-[640px]:flex-wrap @max-[640px]:items-baseline"
          data-testid={`task-row-title-${task.id}`}
        >
          {/* Its click bubbles to the row, which opens the task; Enter and Space are native. */}
          <button
            type="button"
            data-task-opener=""
            className="flex min-w-0 cursor-pointer items-center text-left focus-visible:outline-none @max-[640px]:min-h-[44px] @max-[640px]:w-full @max-[640px]:basis-full @max-[640px]:py-1"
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
          {task.goal && (
            <span
              className="inline-flex min-w-0 max-w-[180px] shrink items-center gap-1 rounded-full border border-border/60 bg-muted px-2 py-0.5 text-xs text-muted-foreground @max-[640px]:max-w-full"
              title={task.goal.title}
              data-testid={`task-row-goal-${task.id}`}
            >
              <TargetIcon aria-hidden className="size-3 shrink-0" />
              <span className="truncate">{task.goal.title}</span>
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
            {source && <TaskSourceMark taskId={task.id} source={source} viewerId={viewerId} />}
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
          <TaskRowMenu
            task={task}
            viewerId={viewerId}
            // The end of a narrow row's second line, however much of it the time takes.
            className="@max-[640px]:ml-auto"
            onMoveError={setMoveError}
          />
        </span>
      </div>
      {moveError != null && (
        <div
          role="alert"
          data-testid={`task-row-move-error-${task.id}`}
          onClick={stop}
          onKeyDown={stop}
          className="ml-[25px] flex items-center justify-between gap-2 rounded-md border border-destructive/30 bg-destructive/5 px-2.5 py-1.5 text-xs text-destructive"
        >
          <span className="min-w-0 wrap-anywhere">{moveError}</span>
          <button
            type="button"
            onClick={() => setMoveError(null)}
            className="shrink-0 font-medium underline underline-offset-2 hover:opacity-80"
          >
            Dismiss
          </button>
        </div>
      )}
      {question != null && (
        <div
          // Under the start of the title: past the icon and the column gap. Reply sits on the
          // question's first line, so it stays put when an open row wraps the question.
          className="ml-[25px] flex min-w-0 items-start gap-2 @max-[640px]:flex-col"
          data-testid={`task-row-subtitle-${task.id}`}
        >
          <span className="flex min-w-0 items-baseline gap-2 @max-[640px]:w-full">
            {/* A div: the question's Markdown renders block elements. */}
            {clampedQuestion.cut && <span className="sr-only">{question}</span>}
            <div
              ref={clampedQuestion.ref}
              aria-hidden={clampedQuestion.cut || undefined}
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
                // Keyed by the text shown: a reworded or re-cut question shows at once, not after
                // the stream throttle, so the cut lands before paint.
                key={clampedQuestion.shown}
                mode="static"
                // The renderer wraps by default; closed, the row stays on one line.
                className={
                  replyOpen
                    ? undefined
                    : // A narrow row wraps, up to three lines: Reply opens the rest.
                      "truncate whitespace-nowrap @max-[640px]:line-clamp-3 @max-[640px]:whitespace-normal"
                }
              >
                {clampedQuestion.shown}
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
              // Under the time, not the ⋯ column: the menu and its gap are 34px wide.
              "mobile-hit-area -mt-px ml-auto shrink-0 @min-[641px]:mr-[34px] @max-[640px]:mt-0 @max-[640px]:ml-0 bg-link text-primary-foreground hover:bg-link/90",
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
