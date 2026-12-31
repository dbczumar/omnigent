// A ticket's sub-tasks in its panel: its ordered child tickets, each with its status and
// target date. Edits go through the parent, so a person who can edit it changes sub-tasks on
// the agent's own boards without opening those boards. A sub-task's own details, such as its
// target date, are set on the sub-task.
import { type DragEvent, type FormEvent, type ReactNode, useState } from "react";
import { useWordClamp } from "@/hooks/useWordClamp";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDownIcon, ArrowUpIcon, GripVerticalIcon, PlusIcon, XIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useViewerId } from "@/hooks/useViewerId";
import { factoryKeys } from "@/lib/factoryApi";
import {
  addSubtask,
  dropSubtask,
  getTaskSubtasks,
  globalTaskKeys,
  type Subtask,
  type SubtaskStatus,
  subtaskTarget,
  moveSubtask,
  type TaskSubtasks as TaskSubtasksData,
  taskSubtaskKeys,
} from "@/lib/globalTasksApi";
import { cn } from "@/lib/utils";
import { questionSentence } from "@/pages/globalTasks/TaskList";
import { questionForViewer, splitAskContext } from "@/projectHome/factoryTicketLabels";
import { formatTargetDate } from "./taskDates";
import { TICKET_SECTION_HEADING_CLASS } from "@/projectHome/factoryBoardStyles";

const TITLE_MAX_CHARS = 200;
const REASON_MAX_CHARS = 500;

const STATUS_TEXT: Record<SubtaskStatus, string> = {
  not_started: "Not started",
  in_progress: "In progress",
  waiting: "Waiting",
  // A stall is raised as a question to the requester, not shown as a state of its own.
  stuck: "In progress",
  done: "Done",
  // The task's lane, header and cancel dialog all say Canceled.
  dropped: "Canceled",
};

const STATUS_TONE: Record<SubtaskStatus, string> = {
  not_started: "bg-muted-foreground/40",
  in_progress: "bg-sky-500",
  waiting: "bg-amber-500",
  stuck: "bg-sky-500",
  done: "bg-emerald-500",
  dropped: "bg-muted-foreground/20",
};

/** A ticket row as the Sub-tasks list shows it; other ticket lists on the panel share it. */
export const TICKET_ROW_CLASS =
  "group flex flex-col gap-1 border-b border-border py-1.5 text-sm last:border-b-0";
/** On a phone the title takes its own line and wraps in full; the rest goes below. */
export const TICKET_ROW_LINE_CLASS = "flex min-w-0 flex-wrap items-center gap-x-2 md:flex-nowrap";

export function TicketRowDot({ status }: { status: SubtaskStatus | null }) {
  return (
    <span
      aria-hidden="true"
      className={cn("size-2 shrink-0 rounded-full", status ? STATUS_TONE[status] : "bg-border")}
    />
  );
}

/** The row's reference and title, which open it. */
export function TicketRowTitle({
  reference,
  title,
  onOpen,
  struck = false,
}: {
  reference: string | null;
  title: string;
  onOpen: (() => void) | null;
  struck?: boolean;
}) {
  return (
    <button
      type="button"
      disabled={!onOpen}
      onClick={onOpen ?? undefined}
      className={cn(
        "min-w-0 flex-1 break-words text-left underline-offset-2 enabled:hover:underline disabled:cursor-default md:truncate",
        struck && "text-muted-foreground line-through",
      )}
    >
      {reference && <span className="mr-1 text-muted-foreground">{reference}</span>}
      {title}
    </button>
  );
}

export function TicketRowStatusText({
  testId,
  emphasis = false,
  children,
}: {
  testId?: string;
  emphasis?: boolean;
  children: ReactNode;
}) {
  return (
    <span
      data-testid={testId}
      className={cn(
        "shrink-0 text-xs",
        emphasis ? "font-medium text-brand-accent" : "text-muted-foreground",
      )}
    >
      {children}
    </span>
  );
}

function subtaskKey(subtask: Subtask): string {
  return `${subtask.project_id}:${subtask.ticket_id}`;
}

const ANY_SUBTASK = () => true;

export function TaskSubtasks({
  projectId,
  ticketId,
  canEdit,
  onOpen,
  canOpen = ANY_SUBTASK,
}: {
  projectId: string;
  ticketId: string;
  /** Editor on the ticket's board, in person. */
  canEdit: boolean;
  /** Opens a sub-task the viewer can read. */
  onOpen: (subtask: Subtask) => void;
  /** Whether *onOpen* has somewhere to take this sub-task. */
  canOpen?: (subtask: Subtask) => boolean;
}) {
  const [adding, setAdding] = useState(false);
  const client = useQueryClient();
  const key = taskSubtaskKeys.task(projectId, ticketId);
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => getTaskSubtasks(projectId, ticketId, signal),
  });
  const change = useMutation({
    mutationFn: (write: () => Promise<TaskSubtasksData>) => write(),
    onSuccess: (data) => {
      client.setQueryData(key, data);
      void client.invalidateQueries({ queryKey: factoryKeys.ticket(projectId, ticketId) });
      void client.invalidateQueries({ queryKey: globalTaskKeys.all });
    },
  });
  const [dragging, setDragging] = useState<string | null>(null);
  const subtasks = query.data?.data ?? [];
  const progress = query.data?.progress ?? null;
  if (!query.data && !canEdit) return null;
  if (query.data && subtasks.length === 0 && !canEdit) return null;

  const move = (subtask: Subtask, position: number) =>
    change.mutate(() => moveSubtask(projectId, ticketId, subtaskTarget(subtask), position));
  const onDrop = (event: DragEvent, position: number) => {
    event.preventDefault();
    const moved = subtasks.find((it) => subtaskKey(it) === dragging);
    setDragging(null);
    if (moved && subtasks.indexOf(moved) !== position) move(moved, position);
  };

  return (
    <section
      aria-label="Sub-tasks"
      data-testid="task-subtasks"
      className="flex flex-col gap-1.5 group-data-[columns=2]/ticket:gap-3"
    >
      <div className="flex items-center gap-2">
        <h3 className={cn("min-w-0 flex-1", TICKET_SECTION_HEADING_CLASS)}>Sub-tasks</h3>
        {progress && progress.total > 0 && (
          <span data-testid="task-subtasks-progress" className="text-xs text-muted-foreground">
            {progress.done} of {progress.total} done
          </span>
        )}
        {canEdit && (
          <Button
            variant="ghost"
            size="icon-xs"
            aria-label="Add sub-task"
            title="Add sub-task"
            data-testid="task-subtasks-add"
            aria-expanded={adding}
            className="shrink-0 text-muted-foreground max-md:size-10"
            onClick={() => setAdding((open) => !open)}
          >
            <PlusIcon className="size-4" />
          </Button>
        )}
      </div>
      {query.isError && (
        <p role="alert" className="text-sm text-muted-foreground">
          Couldn’t load the sub-tasks.
        </p>
      )}
      {query.isSuccess && subtasks.length === 0 && !adding && (
        <p data-testid="task-subtasks-empty" className="text-sm text-muted-foreground">
          No sub-tasks yet.
        </p>
      )}
      <ol className="flex flex-col empty:hidden">
        {subtasks.map((subtask, index) => (
          <SubtaskRow
            key={subtaskKey(subtask)}
            subtask={subtask}
            index={index}
            count={subtasks.length}
            canEdit={canEdit && subtask.editable}
            canMove={canEdit}
            busy={change.isPending}
            dragging={dragging === subtaskKey(subtask)}
            onDragStart={() => setDragging(subtaskKey(subtask))}
            onDragEnd={() => setDragging(null)}
            onDrop={(event) => onDrop(event, index)}
            onMove={(position) => move(subtask, position)}
            onOpen={canOpen(subtask) ? () => onOpen(subtask) : null}
            onDrop_={(reason) =>
              change.mutate(() => dropSubtask(projectId, ticketId, subtaskTarget(subtask), reason))
            }
          />
        ))}
      </ol>
      {change.isError && (
        <p role="alert" className="text-sm text-destructive">
          {change.error instanceof Error ? change.error.message : "Couldn’t change the sub-task."}
        </p>
      )}
      {canEdit && adding && (
        <AddSubtask
          busy={change.isPending}
          onClose={() => setAdding(false)}
          onAdd={(title) => change.mutateAsync(() => addSubtask(projectId, ticketId, { title }))}
        />
      )}
    </section>
  );
}

function SubtaskQuestion({ question }: { question: string }) {
  const viewerId = useViewerId();
  // Only the question, as the Tasks row shows it; the rest of the ask stays on the sub-task,
  // which the row opens.
  const sentence = questionSentence(
    splitAskContext(questionForViewer(question, viewerId)).question,
  );
  const { ref, shown, cut } = useWordClamp<HTMLParagraphElement>(sentence, {
    enabled: !!sentence,
  });
  if (!sentence) return null;
  return (
    <>
      {cut && <span className="sr-only">{sentence}</span>}
      <p
        ref={ref}
        data-testid="task-subtask-question"
        className="line-clamp-3 pl-6 text-xs wrap-anywhere text-muted-foreground"
        aria-hidden={cut || undefined}
        title={cut ? sentence : undefined}
      >
        {shown}
      </p>
    </>
  );
}

function SubtaskRow({
  subtask,
  index,
  count,
  canEdit,
  canMove,
  busy,
  dragging,
  onDragStart,
  onDragEnd,
  onDrop,
  onMove,
  onOpen,
  onDrop_,
}: {
  subtask: Subtask;
  index: number;
  count: number;
  canEdit: boolean;
  canMove: boolean;
  busy: boolean;
  dragging: boolean;
  onDragStart: () => void;
  onDragEnd: () => void;
  onDrop: (event: DragEvent) => void;
  onMove: (position: number) => void;
  onOpen: (() => void) | null;
  onDrop_: (reason: string) => void;
}) {
  const [reason, setReason] = useState<string | null>(null);
  const status = subtask.status;
  const finished = status === "done" || status === "dropped";
  const title = subtask.title ?? "A ticket you can’t see";
  const reference = subtask.number ? `T-${subtask.number}` : null;

  function drop(event: FormEvent) {
    event.preventDefault();
    const why = reason?.trim();
    if (!why) return;
    setReason(null);
    onDrop_(why);
  }

  return (
    <li
      data-testid={`task-subtask-${subtask.ticket_id}`}
      draggable={canMove && reason === null}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      onDragOver={(event) => {
        if (canMove) event.preventDefault();
      }}
      onDrop={onDrop}
      className={cn(TICKET_ROW_CLASS, dragging && "opacity-50")}
    >
      {/* On a phone the title takes its own line and wraps in full; its date, status and
          move buttons go on the line below. */}
      <div className={TICKET_ROW_LINE_CLASS}>
        {canMove && (
          <GripVerticalIcon
            aria-hidden="true"
            className="size-3.5 shrink-0 cursor-grab text-muted-foreground/60"
          />
        )}
        <TicketRowDot status={status} />
        <TicketRowTitle
          reference={reference}
          title={title}
          onOpen={subtask.hidden ? null : onOpen}
          struck={status === "dropped"}
        />
        <span aria-hidden="true" className="hidden max-md:block max-md:basis-full" />
        {subtask.target_date && (
          <span className="shrink-0 text-xs text-muted-foreground">
            {formatTargetDate(subtask.target_date)}
          </span>
        )}
        <TicketRowStatusText
          testId={`task-subtask-status-${subtask.ticket_id}`}
          emphasis={subtask.needs_you}
        >
          {subtask.needs_you ? "Waiting on you" : status ? STATUS_TEXT[status] : "Gone"}
        </TicketRowStatusText>
        {canMove && (
          // A phone has no hover, so its move buttons always show.
          <span className="flex shrink-0 items-center opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 max-md:ml-auto max-md:opacity-100">
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={`Move “${title}” up`}
              disabled={busy || index === 0}
              onClick={() => onMove(index - 1)}
            >
              <ArrowUpIcon className="size-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={`Move “${title}” down`}
              disabled={busy || index === count - 1}
              onClick={() => onMove(index + 1)}
            >
              <ArrowDownIcon className="size-3.5" />
            </Button>
            {canEdit && !finished && (
              <Button
                variant="ghost"
                size="icon-xs"
                aria-label={`Drop “${title}”`}
                disabled={busy}
                onClick={() => setReason("")}
              >
                <XIcon className="size-3.5" />
              </Button>
            )}
          </span>
        )}
      </div>
      {subtask.needs_you && subtask.question && <SubtaskQuestion question={subtask.question} />}
      {reason !== null && (
        <form onSubmit={drop} className="flex items-center gap-1.5 pl-6">
          <Input
            aria-label="Why drop it?"
            placeholder="Why drop it?"
            value={reason}
            maxLength={REASON_MAX_CHARS}
            autoFocus
            className="h-7"
            onChange={(event) => setReason(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") setReason(null);
            }}
          />
          <Button type="submit" size="xs" disabled={!reason.trim() || busy}>
            Drop
          </Button>
          <Button type="button" variant="ghost" size="xs" onClick={() => setReason(null)}>
            Cancel
          </Button>
        </form>
      )}
    </li>
  );
}

function AddSubtask({
  busy,
  onAdd,
  onClose,
}: {
  busy: boolean;
  onAdd: (title: string) => Promise<unknown>;
  onClose: () => void;
}) {
  const [title, setTitle] = useState("");
  async function add(event: FormEvent) {
    event.preventDefault();
    const trimmed = title.trim();
    if (!trimmed || busy) return;
    try {
      await onAdd(trimmed);
      setTitle("");
    } catch {
      // The section shows the error; keep what was typed.
    }
  }
  return (
    <form onSubmit={add} className="flex items-center gap-1.5">
      <Input
        aria-label="New sub-task"
        placeholder="Sub-task title"
        value={title}
        maxLength={TITLE_MAX_CHARS}
        autoFocus
        className="h-7 flex-1"
        onChange={(event) => setTitle(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Escape") onClose();
        }}
      />
      <Button type="submit" size="xs" disabled={!title.trim() || busy}>
        Add
      </Button>
    </form>
  );
}
