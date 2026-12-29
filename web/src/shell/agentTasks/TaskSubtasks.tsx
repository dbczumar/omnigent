// A ticket's sub-tasks in its panel: its ordered child tickets, each with its status and
// target date. Edits go through the parent, so a person who can edit it changes sub-tasks on
// the agent's own boards without opening those boards. A sub-task's own details, such as its
// target date, are set on the sub-task.
import { type DragEvent, type FormEvent, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDownIcon, ArrowUpIcon, GripVerticalIcon, PlusIcon, XIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useViewerId } from "@/hooks/useViewerId";
import { factoryKeys } from "@/lib/factoryApi";
import {
  addMilestone,
  dropMilestone,
  getTaskMilestones,
  globalTaskKeys,
  type Milestone,
  type MilestoneStatus,
  milestoneTarget,
  moveMilestone,
  type TaskMilestones as TaskMilestonesData,
  taskMilestoneKeys,
} from "@/lib/globalTasksApi";
import { cn } from "@/lib/utils";
import { questionForViewer } from "@/projectHome/factoryTicketLabels";
import { formatTargetDate } from "./taskDates";
import { TICKET_SECTION_HEADING_CLASS } from "@/projectHome/factoryBoardStyles";

const TITLE_MAX_CHARS = 200;
const REASON_MAX_CHARS = 500;

const STATUS_TEXT: Record<MilestoneStatus, string> = {
  not_started: "Not started",
  in_progress: "In progress",
  waiting: "Waiting",
  // A stall is raised as a question to the requester, not shown as a state of its own.
  stuck: "In progress",
  done: "Done",
  dropped: "Dropped",
};

const STATUS_TONE: Record<MilestoneStatus, string> = {
  not_started: "bg-muted-foreground/40",
  in_progress: "bg-sky-500",
  waiting: "bg-amber-500",
  stuck: "bg-sky-500",
  done: "bg-emerald-500",
  dropped: "bg-muted-foreground/20",
};

function milestoneKey(milestone: Milestone): string {
  return `${milestone.project_id}:${milestone.ticket_id}`;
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
  onOpen: (subtask: Milestone) => void;
  /** Whether *onOpen* has somewhere to take this sub-task. */
  canOpen?: (subtask: Milestone) => boolean;
}) {
  const [adding, setAdding] = useState(false);
  const client = useQueryClient();
  const key = taskMilestoneKeys.task(projectId, ticketId);
  const query = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => getTaskMilestones(projectId, ticketId, signal),
  });
  const change = useMutation({
    mutationFn: (write: () => Promise<TaskMilestonesData>) => write(),
    onSuccess: (data) => {
      client.setQueryData(key, data);
      void client.invalidateQueries({ queryKey: factoryKeys.ticket(projectId, ticketId) });
      void client.invalidateQueries({ queryKey: globalTaskKeys.all });
    },
  });
  const [dragging, setDragging] = useState<string | null>(null);
  const milestones = query.data?.data ?? [];
  const progress = query.data?.progress ?? null;
  if (!query.data && !canEdit) return null;
  if (query.data && milestones.length === 0 && !canEdit) return null;

  const move = (milestone: Milestone, position: number) =>
    change.mutate(() => moveMilestone(projectId, ticketId, milestoneTarget(milestone), position));
  const onDrop = (event: DragEvent, position: number) => {
    event.preventDefault();
    const moved = milestones.find((it) => milestoneKey(it) === dragging);
    setDragging(null);
    if (moved && milestones.indexOf(moved) !== position) move(moved, position);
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
      {query.isSuccess && milestones.length === 0 && !adding && (
        <p data-testid="task-subtasks-empty" className="text-sm text-muted-foreground">
          No sub-tasks yet.
        </p>
      )}
      <ol className="flex flex-col empty:hidden">
        {milestones.map((milestone, index) => (
          <SubtaskRow
            key={milestoneKey(milestone)}
            milestone={milestone}
            index={index}
            count={milestones.length}
            canEdit={canEdit && milestone.editable}
            canMove={canEdit}
            busy={change.isPending}
            dragging={dragging === milestoneKey(milestone)}
            onDragStart={() => setDragging(milestoneKey(milestone))}
            onDragEnd={() => setDragging(null)}
            onDrop={(event) => onDrop(event, index)}
            onMove={(position) => move(milestone, position)}
            onOpen={canOpen(milestone) ? () => onOpen(milestone) : null}
            onDrop_={(reason) =>
              change.mutate(() =>
                dropMilestone(projectId, ticketId, milestoneTarget(milestone), reason),
              )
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
          onAdd={(title) => change.mutateAsync(() => addMilestone(projectId, ticketId, { title }))}
        />
      )}
    </section>
  );
}

function SubtaskQuestion({ question }: { question: string }) {
  const viewerId = useViewerId();
  return (
    <p className="pl-6 text-xs text-muted-foreground">{questionForViewer(question, viewerId)}</p>
  );
}

function SubtaskRow({
  milestone,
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
  milestone: Milestone;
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
  const status = milestone.status;
  const finished = status === "done" || status === "dropped";
  const title = milestone.title ?? "A ticket you can’t see";
  const reference = milestone.number ? `T-${milestone.number}` : null;

  function drop(event: FormEvent) {
    event.preventDefault();
    const why = reason?.trim();
    if (!why) return;
    setReason(null);
    onDrop_(why);
  }

  return (
    <li
      data-testid={`task-subtask-${milestone.ticket_id}`}
      draggable={canMove && reason === null}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      onDragOver={(event) => {
        if (canMove) event.preventDefault();
      }}
      onDrop={onDrop}
      className={cn(
        "group flex flex-col gap-1 border-b border-border py-1.5 text-sm last:border-b-0",
        dragging && "opacity-50",
      )}
    >
      {/* On a phone the title takes its own line and wraps in full; its date, status and
          move buttons go on the line below. */}
      <div className="flex min-w-0 flex-wrap items-center gap-x-2 md:flex-nowrap">
        {canMove && (
          <GripVerticalIcon
            aria-hidden="true"
            className="size-3.5 shrink-0 cursor-grab text-muted-foreground/60"
          />
        )}
        <span
          aria-hidden="true"
          className={cn("size-2 shrink-0 rounded-full", status ? STATUS_TONE[status] : "bg-border")}
        />
        <button
          type="button"
          disabled={milestone.hidden || !onOpen}
          onClick={onOpen ?? undefined}
          className={cn(
            "min-w-0 flex-1 break-words text-left underline-offset-2 enabled:hover:underline disabled:cursor-default md:truncate",
            status === "dropped" && "text-muted-foreground line-through",
          )}
        >
          {reference && <span className="mr-1 text-muted-foreground">{reference}</span>}
          {title}
        </button>
        <span aria-hidden="true" className="hidden max-md:block max-md:basis-full" />
        {milestone.target_date && (
          <span className="shrink-0 text-xs text-muted-foreground">
            {formatTargetDate(milestone.target_date)}
          </span>
        )}
        <span
          data-testid={`task-subtask-status-${milestone.ticket_id}`}
          className={cn(
            "shrink-0 text-xs",
            milestone.needs_you ? "font-medium text-brand-accent" : "text-muted-foreground",
          )}
        >
          {milestone.needs_you ? "Waiting on you" : status ? STATUS_TEXT[status] : "Gone"}
        </span>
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
      {milestone.needs_you && milestone.question && (
        <SubtaskQuestion question={milestone.question} />
      )}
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
