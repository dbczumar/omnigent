// A task's progress card in an agent's chat: what just changed, the task's live state, and what
// is next, or the question it waits on the person for. The card leads with the change, so a
// first-time reader sees what happened in one line.
import { ListTodoIcon, MessageCircleQuestionMarkIcon, TargetIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { TaskLifecycleState } from "@/lib/globalTasksApi";
import { cn } from "@/lib/utils";
import { TOOL_SURFACE_WIDTH_CLASS } from "./toolSurface";

export type { TaskLifecycleState };
export type TaskProgressCardStatus =
  "new" | "progress" | "waiting" | "answered" | "retired" | "done";
export type TaskProgressState = TaskProgressCardStatus;

export interface TaskProgressAsk {
  title: string;
  question: string;
  answer?: string;
  answeredByYou?: boolean;
}

export interface TaskProgressCardModel {
  ticketId: string;
  number: number;
  title: string;
  state: TaskProgressState;
  /** The live lifecycle; when present it decides the status, so a running task never reads "New". */
  lifecycleState?: TaskLifecycleState | null;
  /** What changed since the last card, e.g. "Started: the export job". Required. */
  changeSummary: string;
  done: number;
  total: number;
  finished: string[];
  planned: string[];
  /** The agent's take on the latest step, as plain text. */
  take: string;
  next: string | null;
  /** Open questions for the person, across the task and its sub-tasks. */
  questions: number;
  waitingOnYou?: boolean;
  ask?: TaskProgressAsk | null;
  doer?: string | null;
  goal?: { id: string; title: string } | null;
  postedAt: number | null;
}

/** Phone controls meet the 44px touch floor; the desktop keeps the compact size. */
const TOUCH_TARGET_CLASS = "min-h-[44px] sm:min-h-0";

/** The card's status after its title, e.g. "New · 0 of 4 done" or "In progress · 2 of 4 done". */
export function taskProgressStatus(card: TaskProgressCardModel): string {
  if (card.state === "retired") return "No longer needed";
  if (card.state === "answered") return "Answered";
  if (card.lifecycleState === "canceled") return "Canceled";
  if (card.state === "done" || card.lifecycleState === "done") return "Done";
  const count = card.total > 0 ? `${card.done} of ${card.total} done` : "";
  const label = lifecycleLabel(card);
  return [label, count].filter(Boolean).join(" · ");
}

function lifecycleLabel(card: TaskProgressCardModel): string {
  if (card.state === "waiting" || card.waitingOnYou) return "Waiting on you";
  switch (card.lifecycleState) {
    case "queued":
      return "New";
    case "running":
      return "In progress";
    case "waiting_on_user":
      return "Waiting on you";
    case "waiting_on_dependency":
      return "Waiting on another task";
    case "paused_budget":
      return "Paused: budget spent";
    case "stuck":
      return "Stuck";
    default:
      break;
  }
  return card.state === "new" ? "New" : "In progress";
}

/** How many questions wait on the person, at least one while the card is waiting. */
function waitingCount(card: TaskProgressCardModel): number {
  if (card.questions > 0) return card.questions;
  return card.state === "waiting" || card.waitingOnYou ? 1 : 0;
}

/** The waiting line's words, e.g. "1 question waiting for you below". */
export function waitingLine(count: number): string {
  return count === 1
    ? "1 question waiting for you below"
    : `${count} questions waiting for you below`;
}

/**
 * Everything a reader sees on the card, as one string. Two cards with the same fingerprint
 * render the same, so the second one is a duplicate.
 */
function renderedFingerprint(card: TaskProgressCardModel): string {
  return JSON.stringify([
    card.title,
    taskProgressStatus(card),
    card.changeSummary.trim(),
    card.done,
    card.total,
    card.finished,
    card.planned,
    visibleTake(card),
    card.next,
    waitingCount(card),
    card.ask ? [card.ask.question, card.ask.answer ?? null] : null,
    card.doer ?? null,
  ]);
}

/**
 * Whether a new card should appear in the chat. Only a change in what the reader sees counts:
 * the first card always shows, and an identical one never does.
 */
export function shouldEmitProgressCard(
  previousCard: TaskProgressCardModel | null | undefined,
  nextCard: TaskProgressCardModel,
): boolean {
  if (!previousCard) return true;
  return renderedFingerprint(previousCard) !== renderedFingerprint(nextCard);
}

/** The take, unless it only repeats the change line, which already leads the card. */
function visibleTake(card: TaskProgressCardModel): string {
  const take = card.take.trim();
  return take && take !== card.changeSummary.trim() ? take : "";
}

export function TaskProgressCard({
  card,
  onOpenTask,
}: {
  card: TaskProgressCardModel;
  /** Opens the task's own chat. Omitted where the task has no chat to open. */
  onOpenTask?: () => void;
}) {
  const status = taskProgressStatus(card);
  const take = visibleTake(card);
  const rows = card.state === "new" ? card.planned : card.finished;
  const waiting = waitingCount(card);
  const accent = card.state === "waiting" || card.waitingOnYou === true;
  const headingId = `task-progress-${card.ticketId}`;
  return (
    <section
      aria-labelledby={headingId}
      data-testid="task-progress-card"
      data-state={card.state}
      className={cn(
        "not-prose flex flex-col gap-1 rounded-md border border-border bg-muted/30 px-3 py-2 text-left text-sm",
        TOOL_SURFACE_WIDTH_CLASS,
      )}
    >
      <div className="flex min-w-0 items-start gap-2">
        <ListTodoIcon className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0 flex-1">
          <h3 id={headingId} className="m-0 line-clamp-2 break-words text-sm font-medium">
            {card.title}
          </h3>
          {status && (
            <p
              className={cn("m-0", accent ? "text-brand-accent" : "text-muted-foreground")}
              data-testid="task-progress-status"
            >
              {status}
            </p>
          )}
        </div>
        {card.goal && (
          <span
            className="flex max-w-[45%] shrink-0 items-center gap-1 truncate text-xs text-muted-foreground"
            data-testid="task-progress-goal"
            title={`Goal: ${card.goal.title}`}
          >
            <TargetIcon className="size-3 shrink-0" aria-hidden />
            <span className="truncate">{card.goal.title}</span>
          </span>
        )}
      </div>
      <p className="m-0 min-w-0 break-words pl-5 font-medium" data-testid="task-progress-change">
        {card.changeSummary}
      </p>
      {take && (
        <p
          className="m-0 min-w-0 break-words pl-5 whitespace-pre-wrap"
          data-testid="task-progress-take"
        >
          {take}
        </p>
      )}
      {card.state === "done" && card.doer && (
        <p className="m-0 min-w-0 pl-5 text-muted-foreground" data-testid="task-progress-doer">
          Done by {card.doer}
        </p>
      )}
      {rows.length > 0 && (
        <ul className="m-0 flex list-none flex-col gap-0.5 p-0 pl-5">
          {rows.map((title, index) => (
            // Two steps may share a title, and the list never reorders in place.
            // oxlint-disable-next-line no-array-index-key
            <li key={`${index}:${title}`} className="min-w-0 break-words text-muted-foreground">
              {card.state === "new" ? "Planned: " : "Finished: "}
              {title}
            </li>
          ))}
        </ul>
      )}
      {card.next && card.state !== "done" && (
        <p className="m-0 min-w-0 pl-5 break-words text-muted-foreground">Next: {card.next}</p>
      )}
      {card.ask && (
        <div className="flex min-w-0 items-start gap-1.5 pl-5" data-testid="task-progress-question">
          <MessageCircleQuestionMarkIcon
            className={cn(
              "mt-0.5 size-3.5 shrink-0",
              waiting ? "text-brand-accent" : "text-muted-foreground",
            )}
            aria-hidden
          />
          <span className="min-w-0 break-words">
            {card.ask.answer
              ? `${card.ask.answeredByYou ? "You answered" : "Answered"}: ${card.ask.answer}`
              : card.ask.question}
          </span>
        </div>
      )}
      {(onOpenTask || waiting > 0) && (
        <div className="flex flex-wrap items-center gap-2 pl-5">
          {onOpenTask && (
            <Button variant="outline" size="sm" className={TOUCH_TARGET_CLASS} onClick={onOpenTask}>
              Open task
            </Button>
          )}
          {waiting > 0 && (
            <span className="text-sm text-brand-accent" data-testid="task-progress-waiting">
              {waitingLine(waiting)}
            </span>
          )}
        </div>
      )}
    </section>
  );
}
