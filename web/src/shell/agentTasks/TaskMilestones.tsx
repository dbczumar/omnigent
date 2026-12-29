// A task's milestones in the task view: its ordered child tickets, each with its status
// and target date, edited in place. Edits go through the task, so a person who can edit
// the task changes milestones on the agent's own boards without opening those boards.
import { type DragEvent, type FormEvent, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDownIcon, ArrowUpIcon, GripVerticalIcon, XIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useViewerId } from "@/hooks/useViewerId";
import { factoryKeys } from "@/lib/factoryApi";
import {
  addMilestone,
  dropMilestone,
  editMilestone,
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

const TITLE_MAX_CHARS = 200;
const REASON_MAX_CHARS = 500;

const STATUS_TEXT: Record<MilestoneStatus, string> = {
  not_started: "Not started",
  in_progress: "In progress",
  waiting: "Waiting",
  stuck: "Stuck",
  done: "Done",
  dropped: "Dropped",
};

const STATUS_TONE: Record<MilestoneStatus, string> = {
  not_started: "bg-muted-foreground/40",
  in_progress: "bg-sky-500",
  waiting: "bg-amber-500",
  stuck: "bg-red-500",
  done: "bg-emerald-500",
  dropped: "bg-muted-foreground/20",
};

function milestoneKey(milestone: Milestone): string {
  return `${milestone.project_id}:${milestone.ticket_id}`;
}

export function TaskMilestones({
  projectId,
  ticketId,
  canEdit,
}: {
  projectId: string;
  ticketId: string;
  /** Editor on the task's board, in person. */
  canEdit: boolean;
}) {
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
      aria-label="Milestones"
      data-testid="task-milestones"
      className="flex flex-col gap-1.5"
    >
      <h3 className="flex items-center justify-between text-xs font-medium tracking-wide text-muted-foreground uppercase">
        <span>Milestones</span>
        {progress && (
          <span data-testid="task-milestones-progress">
            {progress.done} of {progress.total} done
          </span>
        )}
      </h3>
      {query.isError && (
        <p role="alert" className="text-sm text-muted-foreground">
          Couldn’t load the milestones.
        </p>
      )}
      <ol className="flex flex-col">
        {milestones.map((milestone, index) => (
          <MilestoneRow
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
            onRename={(title) =>
              change.mutate(() =>
                editMilestone(projectId, ticketId, milestoneTarget(milestone), { title }),
              )
            }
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
          {change.error instanceof Error ? change.error.message : "Couldn’t change the milestone."}
        </p>
      )}
      {canEdit && (
        <AddMilestone
          busy={change.isPending}
          onAdd={(title, targetDate) =>
            change.mutateAsync(() =>
              addMilestone(projectId, ticketId, {
                title,
                ...(targetDate ? { target_date: targetDate } : {}),
              }),
            )
          }
        />
      )}
    </section>
  );
}

function MilestoneQuestion({ question }: { question: string }) {
  const viewerId = useViewerId();
  return (
    <p className="pl-6 text-xs text-muted-foreground">{questionForViewer(question, viewerId)}</p>
  );
}

function MilestoneRow({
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
  onRename,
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
  onRename: (title: string) => void;
  onDrop_: (reason: string) => void;
}) {
  const [renaming, setRenaming] = useState<string | null>(null);
  const [reason, setReason] = useState<string | null>(null);
  const status = milestone.status;
  const finished = status === "done" || status === "dropped";
  const title = milestone.title ?? "A ticket you can’t see";
  const reference = milestone.number ? `T-${milestone.number}` : null;

  // Enter submits and then the field's blur fires too; only the first one renames.
  const renameSent = useRef(false);
  function rename(event: FormEvent) {
    event.preventDefault();
    if (renameSent.current) return;
    renameSent.current = true;
    const next = renaming?.trim();
    setRenaming(null);
    if (next && next !== milestone.title) onRename(next);
  }
  function drop(event: FormEvent) {
    event.preventDefault();
    const why = reason?.trim();
    if (!why) return;
    setReason(null);
    onDrop_(why);
  }

  return (
    <li
      data-testid={`task-milestone-${milestone.ticket_id}`}
      draggable={canMove && renaming === null && reason === null}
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
      <div className="flex min-w-0 items-center gap-2">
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
        {renaming !== null ? (
          <form onSubmit={rename} className="flex min-w-0 flex-1 items-center gap-1.5">
            <Input
              aria-label="Milestone name"
              value={renaming}
              maxLength={TITLE_MAX_CHARS}
              autoFocus
              className="h-7"
              onChange={(event) => setRenaming(event.target.value)}
              onBlur={rename}
              onKeyDown={(event) => {
                if (event.key === "Escape") setRenaming(null);
              }}
            />
          </form>
        ) : (
          <button
            type="button"
            disabled={!canEdit || finished}
            title={canEdit && !finished ? "Rename" : undefined}
            onClick={() => {
              renameSent.current = false;
              setRenaming(milestone.title ?? "");
            }}
            className={cn(
              "min-w-0 flex-1 truncate text-left disabled:cursor-default",
              status === "dropped" && "text-muted-foreground line-through",
            )}
          >
            {reference && <span className="mr-1 text-muted-foreground">{reference}</span>}
            {title}
          </button>
        )}
        {milestone.target_date && (
          <span className="shrink-0 text-xs text-muted-foreground">
            {formatTargetDate(milestone.target_date)}
          </span>
        )}
        <span
          data-testid={`task-milestone-status-${milestone.ticket_id}`}
          className={cn(
            "shrink-0 text-xs",
            milestone.needs_you ? "font-medium text-brand-accent" : "text-muted-foreground",
          )}
        >
          {milestone.needs_you ? "Waiting on you" : status ? STATUS_TEXT[status] : "Gone"}
        </span>
        {canMove && (
          <span className="flex shrink-0 items-center opacity-0 group-focus-within:opacity-100 group-hover:opacity-100">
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
        <MilestoneQuestion question={milestone.question} />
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

function AddMilestone({
  busy,
  onAdd,
}: {
  busy: boolean;
  onAdd: (title: string, targetDate: string | null) => Promise<unknown>;
}) {
  const [title, setTitle] = useState("");
  const [targetDate, setTargetDate] = useState("");
  async function add(event: FormEvent) {
    event.preventDefault();
    const trimmed = title.trim();
    if (!trimmed || busy) return;
    try {
      await onAdd(trimmed, targetDate || null);
      setTitle("");
      setTargetDate("");
    } catch {
      // The section shows the error; keep what was typed.
    }
  }
  return (
    <form onSubmit={add} className="flex items-center gap-1.5">
      <Input
        aria-label="New milestone"
        placeholder="Add a milestone…"
        value={title}
        maxLength={TITLE_MAX_CHARS}
        className="h-7 flex-1"
        onChange={(event) => setTitle(event.target.value)}
      />
      <Input
        aria-label="Target date"
        type="date"
        value={targetDate}
        className="h-7 w-36"
        onChange={(event) => setTargetDate(event.target.value)}
      />
      <Button type="submit" size="xs" aria-label="Add milestone" disabled={!title.trim() || busy}>
        Add
      </Button>
    </form>
  );
}
