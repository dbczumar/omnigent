import { useQuery } from "@tanstack/react-query";
import { ListChecksIcon } from "lucide-react";
import { useMemo, useState } from "react";

import { UrgentMark } from "@/components/TicketPriority";
import {
  type AgentTaskFilter,
  agentTaskKeys,
  type GlobalTask,
  approvalWait,
  handOffStatus,
  listAgentTasks,
  PAUSED_BUDGET_LABEL,
  waitingMilestoneTask,
} from "@/lib/globalTasksApi";
import {
  canEditOmniAgent,
  formatUsd,
  type PaidByAgent,
  paidByLine,
  getOmniAgentSpend,
  type OmniAgent,
  omniAgentSpendQueryKey,
  spendSummary,
} from "@/lib/omniAgentsApi";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { useViewerId } from "@/hooks/useViewerId";
import { AgentSessionApprovalCards, useAgentSessionApprovals } from "./AgentSessionApprovals";
import { projectHomePath } from "@/projectHome/projectHomeNavigation";
import { AnswerInPlace } from "@/pages/globalTasks/AnswerInPlace";
import { compareTasks } from "@/pages/globalTasks/taskGrouping";
import { personName, questionForViewer } from "@/projectHome/factoryTicketLabels";
import {
  hideTaskDetail,
  openTask as focusTask,
  showTaskDetail,
  useFocusedTask,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { TaskDetail } from "./TaskDetail";
import { useBoardAgent } from "./useBoardAgent";
import { listedTaskState, type TaskState } from "./taskState";
import { TASK_LIST_TITLE_CLASS } from "./taskTitle";
import { retryTransientErrors } from "@/lib/queryRetry";
import { currentBriefWording } from "./taskBriefWording";

const DAY_SECONDS = 24 * 3600;

/** Refetch often enough that a new question shows up while the chat is open. */
const AGENT_TASKS_REFETCH_MS = 30_000;

/**
 * The agent's tasks under *filter*, read from its admin board. The questions waiting on the
 * viewer come under any filter, so the default one feeds the tab's count.
 */
export function useAgentTasks(projectId: string | null, filter: AgentTaskFilter = "mine") {
  return useQuery({
    queryKey: agentTaskKeys.board(projectId ?? "", filter),
    queryFn: ({ signal }) => listAgentTasks(projectId as string, filter, signal),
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
    retry: retryTransientErrors,
    refetchInterval: AGENT_TASKS_REFETCH_MS,
  });
}

const FILTER_LABELS: Record<AgentTaskFilter, string> = {
  mine: "Mine",
  projects: "From my projects",
  all: "All",
};

/**
 * The filters a viewer can pick: All is for the agent's owner and Managers, and Omni is only
 * ever its owner's, so it has none to pick from.
 */
export function agentTaskFilters(agent: OmniAgent | null): AgentTaskFilter[] {
  if (agent == null || agent.builtin === "omni") return [];
  return canEditOmniAgent(agent) ? ["mine", "projects", "all"] : ["mine", "projects"];
}

/** How many questions on the agent's board are waiting on the viewer, for the tab's count. */
export function useAgentTasksWaitingCount(projectId: string | null): number {
  const { data } = useAgentTasks(projectId);
  const agent = useBoardAgent(projectId ?? "") ?? null;
  const approvals = useAgentSessionApprovals(projectId ? (agent?.name ?? null) : null);
  const questions = useMemo(() => (data ?? []).filter((task) => task.needs_you).length, [data]);
  return questions + approvals.items.length;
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
  // Kept here, above the list, so the filter survives opening a task and coming back.
  const [picked, setPicked] = useState<AgentTaskFilter>("mine");
  if (conversationId && focused && detailShown) {
    return (
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden"
        data-testid="agent-task-detail-panel"
      >
        <TaskDetail
          key={`${focused.projectId}:${focused.ticketId}`}
          projectId={focused.projectId}
          ticketId={focused.ticketId}
          onBack={() => hideTaskDetail(conversationId)}
          onOpenTask={(task) => focusTask(conversationId, task)}
        />
      </div>
    );
  }
  return (
    <AgentTaskList
      projectId={projectId}
      conversationId={conversationId}
      picked={picked}
      onPick={setPicked}
    />
  );
}

function AgentTaskList({
  projectId,
  conversationId,
  picked,
  onPick,
}: {
  projectId: string;
  conversationId: string | null;
  picked: AgentTaskFilter;
  onPick: (filter: AgentTaskFilter) => void;
}) {
  const navigate = useNavigate();
  const agent = useBoardAgent(projectId) ?? null;
  const filters = agentTaskFilters(agent);
  // Omni's board and the agents it made are its owner's alone, so it lists all of them. A
  // filter the viewer lost, such as All after being moved down to Editor, falls back to Mine.
  const filter: AgentTaskFilter =
    agent?.builtin === "omni" ? "all" : filters.includes(picked) ? picked : "mine";
  const { data, error, isLoading } = useAgentTasks(projectId, filter);
  const spend = useAgentSpend(projectId).data;
  const agentName = agent?.name ?? null;
  const viewerId = useViewerId();
  const requesterOf = (task: GlobalTask): string | null => {
    if (filter !== "all" || filters.length === 0 || !task.requested_by) return null;
    return task.requested_by === viewerId ? "you" : personName(task.requested_by);
  };
  const { waiting, open, done } = useMemo(() => splitAgentTasks(data ?? []), [data]);
  // A tool approval in the agent's own sessions waits on the viewer just like a question.
  const approvals = useAgentSessionApprovals(agentName);
  const waitingCount = waiting.length + approvals.items.length;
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

  // The month's results sit beside its spend, so they're for the same people.
  const activity = agent != null && canEditOmniAgent(agent) ? (agent.activity ?? null) : null;
  const showSpend = spend?.tracked === true;
  const filterBar =
    filters.length > 0 ? (
      <div
        role="group"
        aria-label="Show tasks"
        className="mb-3 flex gap-1"
        data-testid="agent-task-filters"
      >
        {filters.map((option) => (
          <button
            key={option}
            type="button"
            aria-pressed={filter === option}
            data-testid={`agent-task-filter-${option}`}
            className={cn(
              // 44px tall on a phone so each tab is easy to tap.
              "min-h-11 rounded-md px-3 py-1 text-xs font-medium md:min-h-0 md:px-2",
              filter === option
                ? "bg-muted text-foreground"
                : "text-muted-foreground hover:bg-muted/60",
            )}
            onClick={() => onPick(option)}
          >
            {FILTER_LABELS[option]}
          </button>
        ))}
      </div>
    ) : null;

  if (isLoading) {
    return (
      <div className="px-4 py-3">
        {filterBar}
        <div className="text-sm text-muted-foreground">Loading tasks…</div>
      </div>
    );
  }
  if (error) {
    return (
      <div className="px-4 py-3">
        {filterBar}
        <div role="alert" className="text-sm text-destructive">
          {error instanceof Error ? error.message : "Couldn't load tasks"}
        </div>
      </div>
    );
  }

  return (
    <div
      className="flex h-full min-h-0 flex-col overflow-y-auto px-4 py-3"
      data-testid="agent-tasks-panel"
    >
      {filterBar}
      {(activity?.summary || showSpend) && (
        <section data-testid="agent-activity" className="mb-4">
          <SectionHeading title="Activity" count="This month" />
          {activity?.summary && (
            <p className="text-xs text-foreground" data-testid="agent-activity-summary">
              {activity.summary}
            </p>
          )}
          {spend && showSpend && (
            <p
              className={cn(
                "text-xs",
                spend.over_limit ? "text-destructive" : "text-muted-foreground",
              )}
              data-testid="agent-spend"
              title="Approximate: every session on this agent's board, at known model prices."
            >
              {spendSummary(spend)}
            </p>
          )}
        </section>
      )}
      {waitingCount > 0 && (
        <section data-testid="agent-tasks-waiting" className="mb-4">
          <SectionHeading title="Waiting on you" count={String(waitingCount)} />
          <div className="flex flex-col gap-2">
            <AgentSessionApprovalCards approvals={approvals} />
            {waiting.map((task) => (
              <WaitingCard
                key={task.id}
                task={task}
                requester={requesterOf(task)}
                viewerId={viewerId}
                onOpen={openTask}
              />
            ))}
          </div>
        </section>
      )}
      {waitingCount === 0 && open.length === 0 && done.length === 0 ? (
        <div
          data-testid="agent-tasks-empty"
          className="flex flex-col items-center gap-1.5 px-6 pt-48 text-center"
        >
          <ListChecksIcon aria-hidden className="mb-1.5 size-6 text-muted-foreground" />
          {/* Omni lists all of its tasks, which are its owner's own, so it reads as Mine. */}
          {filter === "mine" || filters.length === 0 ? (
            <>
              <p className="text-ui font-medium">
                {agent?.builtin === "omni" ? "Nothing yet." : "No tasks yet"}
              </p>
              <p className="max-w-64 text-sm text-muted-foreground">
                Ask {agentName ?? "the agent"} for something and it shows up here.
              </p>
            </>
          ) : (
            <p className="text-ui font-medium">
              {filter === "projects" ? "Nothing from your projects" : "No tasks"}
            </p>
          )}
        </div>
      ) : (
        <section data-testid="agent-tasks-open">
          <SectionHeading title="Tasks" count={`${open.length} open`} />
          {open.map((task) => (
            <TaskItem
              key={task.id}
              task={task}
              cost={costOf(task)}
              requester={requesterOf(task)}
              viewerId={viewerId}
              onOpen={openTask}
            />
          ))}
          {done.length > 0 && (
            <>
              <SectionHeading title="Done this week" count={String(done.length)} />
              {done.map((task) => (
                <TaskItem
                  key={task.id}
                  task={task}
                  cost={costOf(task)}
                  requester={requesterOf(task)}
                  viewerId={viewerId}
                  onOpen={openTask}
                />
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

function WaitingCard({
  task,
  requester,
  viewerId,
  onOpen,
}: {
  task: GlobalTask;
  /** Who asked for the task, shown under All. */
  requester: string | null;
  viewerId: string | null;
  onOpen: (task: GlobalTask) => void;
}) {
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
          {questionForViewer(
            asked.ask?.question ?? approvalWait(asked) ?? asked.needs_human ?? task.title,
            viewerId,
          )}
        </span>
        <UrgentMark priority={task.priority} />
      </div>
      <div className="mt-0.5 truncate text-xs text-muted-foreground">
        {[
          task.title,
          milestone ? `on “${milestone.title}”` : null,
          task.via ? `via ${task.via}` : null,
          requester ? `requested by ${requester}` : null,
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
  requester,
  viewerId,
  onOpen,
}: {
  task: GlobalTask;
  cost: TaskCost | null;
  /** Who asked for the task, shown under All. */
  requester: string | null;
  viewerId: string | null;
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
      <div className="flex items-start gap-2 md:items-center">
        <span
          className={cn(TASK_LIST_TITLE_CLASS, "flex-1 text-sm font-semibold")}
          data-testid={`agent-task-title-${task.id}`}
        >
          {task.title}
        </span>
        <UrgentMark priority={task.priority} />
      </div>
      {task.latest_update && (
        <div className="truncate text-xs text-muted-foreground">
          {questionForViewer(currentBriefWording(task.latest_update), viewerId, {
            address: task.ask != null,
          })}
        </div>
      )}
      <div className="mt-1 flex items-center gap-2 text-xs">
        <StateChip task={task} />
        {task.progress && (
          <span data-testid={`agent-task-progress-${task.id}`} className="text-muted-foreground">
            {task.progress.done}/{task.progress.total} done
          </span>
        )}
        {task.via && <span className="text-muted-foreground">via {task.via}</span>}
        {requester && (
          <span
            className="truncate text-muted-foreground"
            data-testid={`agent-task-requester-${task.id}`}
          >
            requested by {requester}
          </span>
        )}
        {task.task_project && <ProjectLink task={task} project={task.task_project} />}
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
      data-testid={`agent-task-project-${task.id}`}
      aria-label={`Open project ${project.name}`}
      className="font-medium text-brand-accent hover:underline"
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

/** The task's state in the requester's words, as its detail shows it; Stuck is a flag beside it. */
function StateChip({ task }: { task: GlobalTask }) {
  const listed = listedTaskState(task);
  const state: TaskState | typeof PAUSED_BUDGET_LABEL =
    (listed === "In progress" || listed === "Not started") && task.paused === "budget"
      ? PAUSED_BUDGET_LABEL
      : listed;
  const tone =
    state === "Waiting on you"
      ? "bg-amber-100 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300"
      : state === PAUSED_BUDGET_LABEL
        ? "bg-sky-50 text-sky-800 dark:bg-sky-950/40 dark:text-sky-300"
        : "bg-muted text-muted-foreground";
  const handOff = handOffStatus(task);
  return (
    <>
      <span className={cn("rounded px-1.5 py-0.5 font-medium", tone)}>{state}</span>
      {handOff && (
        <span
          className="rounded bg-muted px-1.5 py-0.5 font-medium text-muted-foreground"
          data-testid={`agent-task-hand-off-${task.id}`}
        >
          {handOff}
        </span>
      )}
      {task.stuck && task.stuck_reason ? (
        <span
          className="rounded bg-red-50 px-1.5 py-0.5 font-medium text-red-700 dark:bg-red-950/40 dark:text-red-300"
          data-testid={`agent-task-stuck-${task.id}`}
        >
          Stuck: {task.stuck_reason}
        </span>
      ) : (
        task.stuck &&
        (state === "In progress" || state === "Not started") && (
          <span className="rounded bg-red-50 px-1.5 py-0.5 font-medium text-red-700 dark:bg-red-950/40 dark:text-red-300">
            Stuck {stuckDays(task)}d
          </span>
        )
      )}
    </>
  );
}
