// A new chat about one task opens on the task's card, not on a blank "what should we work on".
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { TaskProgressCard } from "@/components/blocks/TaskProgressCard";
import { useViewerId } from "@/hooks/useViewerId";
import type { Ticket } from "@/lib/factoryApi";
import {
  getTaskSubtasks,
  taskSubtaskKeys,
  type TaskSubtasks as TaskSubtasksData,
} from "@/lib/globalTasksApi";
import type { TaskProgressCard as TaskProgressCardFields } from "@/lib/taskNotice";
import { askNeedsViewer } from "@/projectHome/factoryTicketDecision";
import { factoryTicketQuery } from "@/projectHome/factoryTicketQuery";

// The "(for <agent> T-n)" an agent adds to a step it files on another board, for that board's
// workers; it must match _FILED_FOR_SUFFIX in omnigent/factory/sub_tasks.py.
const FILED_FOR_SUFFIX = /\s*\(for [^()]+ T-\d+\)\s*$/;

/** *title* as a person reads it: without the suffix naming the task a step is for. */
export function shownSubtaskTitle(title: string): string {
  return title.replace(FILED_FOR_SUFFIX, "") || title;
}

/**
 * *ticket*'s card as its chat first shows it: its title, how far it is, its sub-tasks, and
 * what's next. Dropped sub-tasks don't count, and one the viewer can't read shows no row.
 */
export function taskChatCard(
  ticket: Pick<Ticket, "id" | "number" | "title" | "completed_at" | "ask">,
  subtasks: TaskSubtasksData | undefined,
  viewerId: string | null = null,
): TaskProgressCardFields {
  const counted = (subtasks?.data ?? []).filter(
    (subtask) => subtask.status !== null && subtask.status !== "dropped",
  );
  const done = counted.filter((subtask) => subtask.status === "done");
  const open = counted.filter((subtask) => subtask.status !== "done");
  const titles = (rows: typeof counted) =>
    rows.flatMap((subtask) => (subtask.title ? [shownSubtaskTitle(subtask.title)] : []));
  const state = ticket.completed_at ? "done" : done.length === 0 ? "new" : "progress";
  const upcoming = titles(open)[0] ?? (state === "new" ? ticket.title : null);
  const questions = counted.filter((subtask) => subtask.needs_you).length;
  const started = titles(counted.filter((subtask) => subtask.status === "in_progress"))[0];
  const taskState = state === "done" ? "done" : subtasks?.progress?.state;
  return {
    ticketId: ticket.id,
    number: ticket.number ?? null,
    title: ticket.title,
    state,
    done: done.length,
    total: counted.length,
    finished: state === "progress" ? titles(done) : [],
    planned: state === "new" ? titles(open) : [],
    take: "",
    next: state === "done" ? null : upcoming,
    questions,
    ...taskChatChange(state, counted.length, done.length, started),
    ...(taskState ? { taskState } : {}),
    waitingOnYou: state !== "done" && (questions > 0 || askNeedsViewer(ticket.ask, viewerId)),
    postedAt: null,
  };
}

const steps = (count: number) => (count === 1 ? "1 step" : `${count} steps`);

/** The head's first line: the task's latest change, as a posted card names its own. */
function taskChatChange(
  state: TaskProgressCardFields["state"],
  total: number,
  done: number,
  started: string | undefined,
): { change?: string } {
  if (state === "done") return { change: "Finished the task" };
  if (started) return { change: `Started: ${started}` };
  if (done > 0) return { change: `Finished ${steps(done)}` };
  return total > 0 ? { change: `Planned ${steps(total)}` } : {};
}

/** The task's card, once its ticket is read; nothing before, so no blank landing flashes. */
export function TaskChatLanding({ projectId, ticketId }: { projectId: string; ticketId: string }) {
  const client = useQueryClient();
  const viewerId = useViewerId();
  const ticket = useQuery(factoryTicketQuery(client, projectId, ticketId));
  const subtasks = useQuery({
    queryKey: taskSubtaskKeys.task(projectId, ticketId),
    queryFn: ({ signal }) => getTaskSubtasks(projectId, ticketId, signal),
  });
  if (!ticket.data) return null;
  return <TaskProgressCard card={taskChatCard(ticket.data, subtasks.data, viewerId)} />;
}
