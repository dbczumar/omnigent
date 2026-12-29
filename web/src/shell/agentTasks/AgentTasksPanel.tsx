import { useQuery } from "@tanstack/react-query";
import { ListChecksIcon } from "lucide-react";
import { useMemo } from "react";

import { UrgentMark } from "@/components/TicketPriority";
import {
  agentTaskKeys,
  type GlobalTask,
  listAgentTasks,
  PAUSED_BUDGET_LABEL,
  waitingMilestoneTask,
} from "@/lib/globalTasksApi";
import {
  formatUsd,
  type PaidByAgent,
  paidByLine,
  getOmniAgentSpend,
  listOmniAgents,
  OMNI_AGENTS_QUERY_KEY,
  omniAgentSpendQueryKey,
  spendSummary,
} from "@/lib/omniAgentsApi";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { AnswerInPlace } from "@/pages/globalTasks/AnswerInPlace";
import { compareTasks } from "@/pages/globalTasks/taskGrouping";
import {
  hideTaskDetail,
  openTask as focusTask,
  showTaskDetail,
  useFocusedTask,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { TaskDetail } from "./TaskDetail";
import { type TaskState, taskState } from "./taskState";

const DAY_SECONDS = 24 * 3600;

/** Refetch often enough that a new question shows up while the chat is open. */
const AGENT_TASKS_REFETCH_MS = 30_000;

/** The agent's tasks and the questions waiting on the viewer, read from its admin board. */
export function useAgentTasks(projectId: string | null) {
  return useQuery({
    queryKey: agentTaskKeys.board(projectId ?? ""),
    queryFn: ({ signal }) => listAgentTasks(projectId as string, signal),
    enabled: projectId != null,
    refetchInterval: AGENT_TASKS_REFETCH_MS,
  });
}

/**
 * The agent's spend, for its owner and Managers; anyone else gets no data, so the
 * panel shows nothing. Refetched with the tasks so a task cost catches up after its
 * snapshot is rebuilt.
 */
export function useAgentSpend(agentId: string | null) {
  return useQuery({
    queryKey: omniAgentSpendQueryKey(agentId ?? ""),
    queryFn: ({ signal }) => getOmniAgentSpend(agentId as string, signal),
    enabled: agentId != null,
    retry: false,
    refetchInterval: AGENT_TASKS_REFETCH_MS,
  });
}

/** The agent's name, from the agents list the nav already loads; null until it arrives. */
function useAgentName(projectId: string): string | null {
  const { data } = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
    select: (agents) =>
      agents.find((agent) => agent.project_id === projectId || agent.id === projectId)?.name ??
      null,
  });
  return data ?? null;
}

/** How many questions on the agent's board are waiting on the viewer, for the tab's count. */
export function useAgentTasksWaitingCount(projectId: string | null): number {
  const { data } = useAgentTasks(projectId);
  return useMemo(() => (data ?? []).filter((task) => task.needs_you).length, [data]);
}

/** Splits a board into Waiting on you and the rest, each in blocking, priority, date, then age order. */
export function splitAgentTasks(tasks: GlobalTask[]): {
  waiting: GlobalTask[];
  open: GlobalTask[];
  done: GlobalTask[];
} {
  const sorted = [...tasks].sort(compareTasks);
  return {
    waiting: sorted.filter((task) => task.needs_you),
    open: sorted.filter((task) => task.state === "in_progress"),
    done: sorted.filter((task) => task.state === "done"),
  };
}

function formatTarget(date: string | null): string | null {
  if (!date) return null;
  const parsed = new Date(`${date}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return date;
  return parsed.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function stuckDays(task: GlobalTask): number {
  return Math.max(2, Math.floor((Date.now() / 1000 - task.updated_at) / DAY_SECONDS));
}

/**
 * The Tasks tab in an agent's chat: questions waiting on you at the top, answered in
 * place, then the agent's tasks with their state and latest update. Opening a task shows
 * its detail here and focuses the chat on it.
 */
export function AgentTasksPanel({
  projectId,
  conversationId,
}: {
  projectId: string;
  /** The chat this panel sits beside; without one, a task opens on its board. */
  conversationId: string | null;
}) {
  const focused = useFocusedTask(conversationId);
  const detailShown = useTaskDetailShown(conversationId);
  if (conversationId && focused && detailShown) {
    return (
      <div
        className="flex h-full min-h-0 flex-col overflow-y-auto"
        data-testid="agent-task-detail-panel"
      >
        <TaskDetail
          key={`${focused.projectId}:${focused.ticketId}`}
          projectId={focused.projectId}
          ticketId={focused.ticketId}
          onBack={() => hideTaskDetail(conversationId)}
        />
      </div>
    );
  }
  return <AgentTaskList projectId={projectId} conversationId={conversationId} />;
}

function AgentTaskList({
  projectId,
  conversationId,
}: {
  projectId: string;
  conversationId: string | null;
}) {
  const navigate = useNavigate();
  const { data, error, isLoading } = useAgentTasks(projectId);
  const spend = useAgentSpend(projectId).data;
  const agentName = useAgentName(projectId);
  const { waiting, open, done } = useMemo(() => splitAgentTasks(data ?? []), [data]);
  // Only the agent's own tasks have a cost here; a task from another agent's board is its own,
  // and a ticket working on a task has its cost counted in that task's.
  // Work it handed to other agents is charged to them, so it's listed by who paid.
  const costOf = (task: GlobalTask): TaskCost | null => {
    if (!spend || task.project_id !== projectId) return null;
    const own = spend.tasks.status === "ready" ? (spend.tasks.by_task[task.id] ?? null) : null;
    const paidBy = spend.tasks.via?.[task.id] ?? [];
    return own == null && paidBy.length === 0 ? null : { own, paidBy };
  };
  const openTask = (task: GlobalTask) => {
    if (conversationId) {
      focusTask(conversationId, {
        projectId: task.project_id,
        ticketId: task.id,
        number: task.number ?? null,
        title: task.title,
      });
      showTaskDetail(conversationId);
    } else if (task.number != null) {
      navigate(`/projects/${task.project_id}/T-${task.number}`);
    }
  };

  if (isLoading) {
    return <div className="p-4 text-sm text-muted-foreground">Loading tasks…</div>;
  }
  if (error) {
    return (
      <div role="alert" className="p-4 text-sm text-destructive">
        {error instanceof Error ? error.message : "Couldn't load tasks"}
      </div>
    );
  }

  return (
    <div
      className="flex h-full min-h-0 flex-col overflow-y-auto px-4 py-3"
      data-testid="agent-tasks-panel"
    >
      {spend?.tracked && (
        <p
          className={cn(
            "mb-3 text-xs",
            spend.over_limit ? "text-destructive" : "text-muted-foreground",
          )}
          data-testid="agent-spend"
          title="Approximate: every session on this agent's board, at known model prices."
        >
          {spendSummary(spend)}
        </p>
      )}
      {waiting.length > 0 && (
        <section data-testid="agent-tasks-waiting" className="mb-4">
          <SectionHeading title="Waiting on you" count={String(waiting.length)} />
          <div className="flex flex-col gap-2">
            {waiting.map((task) => (
              <WaitingCard key={task.id} task={task} onOpen={openTask} />
            ))}
          </div>
        </section>
      )}
      {waiting.length === 0 && open.length === 0 && done.length === 0 ? (
        <div
          data-testid="agent-tasks-empty"
          className="flex flex-col items-center gap-1.5 px-6 pt-48 text-center"
        >
          <ListChecksIcon aria-hidden className="mb-1.5 size-6 text-muted-foreground" />
          <p className="text-ui font-medium">No tasks yet</p>
          <p className="max-w-64 text-sm text-muted-foreground">
            Ask {agentName ?? "the agent"} for something and it shows up here.
          </p>
        </div>
      ) : (
        <section data-testid="agent-tasks-open">
          <SectionHeading title="Tasks" count={`${open.length} open`} />
          {open.map((task) => (
            <TaskItem key={task.id} task={task} cost={costOf(task)} onOpen={openTask} />
          ))}
          {done.length > 0 && (
            <>
              <SectionHeading title="Done this week" count={String(done.length)} />
              {done.map((task) => (
                <TaskItem key={task.id} task={task} cost={costOf(task)} onOpen={openTask} />
              ))}
            </>
          )}
        </section>
      )}
    </div>
  );
}

function SectionHeading({ title, count }: { title: string; count: string }) {
  return (
    <h3 className="mb-2 mt-1 flex items-center justify-between text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
      <span>{title}</span>
      <span>{count}</span>
    </h3>
  );
}

function WaitingCard({ task, onOpen }: { task: GlobalTask; onOpen: (task: GlobalTask) => void }) {
  const target = formatTarget(task.target_date);
  // A question on one of the task's milestones is answered on that milestone.
  const milestone = task.ask == null ? (task.waiting_on ?? null) : null;
  const asked = milestone ? waitingMilestoneTask(task) : task;
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid={`agent-task-waiting-${task.id}`}
      className="cursor-pointer rounded-lg border border-pink-300 bg-pink-50/60 px-3 py-2.5 dark:border-pink-800 dark:bg-pink-950/30"
      onClick={() => onOpen(task)}
      onKeyDown={(event) => {
        if (event.key === "Enter") onOpen(task);
      }}
    >
      <div className="flex items-start gap-2 text-sm font-semibold">
        <span className="min-w-0 flex-1">
          {asked.ask?.question ?? asked.needs_human ?? task.title}
        </span>
        <UrgentMark priority={task.priority} />
      </div>
      <div className="mt-0.5 truncate text-xs text-muted-foreground">
        {[
          task.title,
          milestone ? `on “${milestone.title}”` : null,
          task.via ? `via ${task.via}` : null,
          target ? `due ${target}` : null,
        ]
          .filter(Boolean)
          .join(" · ")}
      </div>
      <AnswerInPlace task={asked} />
    </div>
  );
}

/** A task's own cost on this agent, and what other agents paid for its milestones. */
interface TaskCost {
  own: number | null;
  paidBy: PaidByAgent[];
}

function TaskItem({
  task,
  cost,
  onOpen,
}: {
  task: GlobalTask;
  cost: TaskCost | null;
  onOpen: (task: GlobalTask) => void;
}) {
  const target = formatTarget(task.target_date);
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid={`agent-task-${task.id}`}
      className="cursor-pointer border-b border-border py-2.5 last:border-b-0 hover:bg-muted/40"
      onClick={() => onOpen(task)}
      onKeyDown={(event) => {
        if (event.key === "Enter") onOpen(task);
      }}
    >
      <div className="flex items-center gap-2">
        <span className="min-w-0 flex-1 truncate text-sm font-semibold">{task.title}</span>
        <UrgentMark priority={task.priority} />
      </div>
      {task.latest_update && (
        <div className="truncate text-xs text-muted-foreground">{task.latest_update}</div>
      )}
      <div className="mt-1 flex items-center gap-2 text-xs">
        <StateChip task={task} />
        {task.progress && (
          <span data-testid={`agent-task-progress-${task.id}`} className="text-muted-foreground">
            {task.progress.done}/{task.progress.total} done
          </span>
        )}
        {task.via && <span className="text-muted-foreground">via {task.via}</span>}
        {target && <span className="text-muted-foreground">{target}</span>}
        {cost != null && (
          <span
            className="ml-auto truncate text-muted-foreground"
            data-testid={`agent-task-cost-${task.id}`}
          >
            {[
              ...(cost.own != null ? [formatUsd(cost.own)] : []),
              ...cost.paidBy.map(paidByLine),
            ].join(" · ")}
          </span>
        )}
      </div>
    </div>
  );
}

/** The task's state in the requester's words, as its detail shows it; Stuck is a flag beside it. */
function StateChip({ task }: { task: GlobalTask }) {
  // The board already answered "is the viewer asked?", so only the stage is left to read.
  const state: TaskState | typeof PAUSED_BUDGET_LABEL = task.needs_you
    ? "Waiting on you"
    : task.state !== "done" && task.paused === "budget"
      ? PAUSED_BUDGET_LABEL
      : taskState({ ask: null, completed_at: null }, task.stage, null);
  const tone =
    state === "Waiting on you"
      ? "bg-amber-100 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300"
      : state === PAUSED_BUDGET_LABEL
        ? "bg-sky-50 text-sky-800 dark:bg-sky-950/40 dark:text-sky-300"
        : "bg-muted text-muted-foreground";
  return (
    <>
      <span className={cn("rounded px-1.5 py-0.5 font-medium", tone)}>{state}</span>
      {task.stuck && state === "In progress" && (
        <span className="rounded bg-red-50 px-1.5 py-0.5 font-medium text-red-700 dark:bg-red-950/40 dark:text-red-300">
          Stuck {stuckDays(task)}d
        </span>
      )}
    </>
  );
}
