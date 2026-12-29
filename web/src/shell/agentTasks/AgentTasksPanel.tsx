import { useQuery } from "@tanstack/react-query";
import { ListChecksIcon } from "lucide-react";
import { useMemo, useState } from "react";

import {
  AGENT_TASKS_DONE_DAYS,
  agentBoardScope,
  type AgentTaskFilter,
  type GlobalTask,
} from "@/lib/globalTasksApi";
import {
  canEditOmniAgent,
  formatUsd,
  paidByLine,
  getOmniAgentSpend,
  type OmniAgent,
  omniAgentSpendQueryKey,
  spendSummary,
} from "@/lib/omniAgentsApi";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { useViewerId } from "@/hooks/useViewerId";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { TaskList, useTaskList } from "@/pages/globalTasks/TaskList";
import { groupTasks } from "@/pages/globalTasks/taskGrouping";
import { personName } from "@/projectHome/factoryTicketLabels";
import {
  hideTaskDetail,
  openTask as focusTask,
  showTaskDetail,
  useFocusedTask,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { TaskDetail } from "./TaskDetail";
import { AgentSessionApprovalCards, useAgentSessionApprovals } from "./AgentSessionApprovals";
import { useBoardAgent } from "./useBoardAgent";
import { retryTransientErrors } from "@/lib/queryRetry";

/** Refetched with the tasks so a task cost catches up after its snapshot is rebuilt. */
const AGENT_SPEND_REFETCH_MS = 30_000;

/**
 * The agent's tasks under *filter*: the Tasks page's query, scoped to its board. The
 * questions waiting on the viewer come under any filter, so the default one feeds the tab's
 * count.
 */
export function useAgentTasks(projectId: string | null, filter: AgentTaskFilter = "mine") {
  return useTaskList(projectId == null ? null : agentBoardScope(projectId, filter));
}

/**
 * The agent's spend, for its owner and Managers; anyone else gets no data, so the
 * panel shows nothing.
 */
export function useAgentSpend(agentId: string | null) {
  return useQuery({
    queryKey: omniAgentSpendQueryKey(agentId ?? ""),
    queryFn: ({ signal }) => getOmniAgentSpend(agentId as string, signal),
    enabled: agentId != null,
    retry: retryTransientErrors,
    refetchInterval: AGENT_SPEND_REFETCH_MS,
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

/** How many questions and tool approvals are waiting on the viewer, for the tab's count. */
export function useAgentTasksWaitingCount(projectId: string | null): number {
  const { data } = useAgentTasks(projectId);
  const approvals = useAgentSessionApprovals(projectId, data?.data);
  const questions = useMemo(
    () => (data?.data ?? []).filter((task) => task.needs_you).length,
    [data],
  );
  return questions + approvals.items.length;
}

/**
 * The Tasks tab in an agent's chat: the Tasks page's list, filtered to the agent, under its
 * own Mine / From my projects / All control and the month's activity. Opening a task shows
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
  const rows = useMemo(() => data?.data ?? [], [data]);
  const groups = useMemo(() => groupTasks(rows, "state"), [rows]);
  // A tool approval in the agent's own sessions waits on the viewer just like a question.
  const approvals = useAgentSessionApprovals(projectId, rows);
  // Only the agent's own tasks have a cost here; a task from another agent's board is its own,
  // and a ticket working on a task has its cost counted in that task's.
  // Work it handed to other agents is charged to them, so it's listed by who paid.
  const costOf = (task: GlobalTask): string | null => {
    if (!spend || task.project_id !== projectId) return null;
    const own = spend.tasks.status === "ready" ? (spend.tasks.by_task[task.id] ?? null) : null;
    const paidBy = spend.tasks.via?.[task.id] ?? [];
    if (own == null && paidBy.length === 0) return null;
    return [...(own != null ? [formatUsd(own)] : []), ...paidBy.map(paidByLine)].join(" · ");
  };
  const openTask = (task: GlobalTask) => {
    if (task.via) {
      // Another agent owns it, so it opens in the viewer's thread with that agent.
      void openGlobalTask(task, navigate);
    } else if (conversationId) {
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

  // The month's results sit beside its spend, so they're for the same people. The nav's list
  // may predate the board being turned on, so a missing count reads as none yet.
  const showActivity = agent != null && canEditOmniAgent(agent);
  const activity = showActivity ? (agent.activity ?? null) : null;
  const results =
    activity != null && (activity.merged_prs || activity.tasks_done)
      ? inThisMonth(activity.summary)
      : "No results yet";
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
      {showActivity && (
        <section data-testid="agent-activity" className="mb-4">
          <SectionHeading title="Activity" count="This month" />
          <p className="text-xs text-foreground" data-testid="agent-activity-summary">
            {results}
          </p>
          {spend && showSpend && (
            <p
              className={cn(
                "text-xs",
                spend.over_limit ? "text-destructive" : "text-muted-foreground",
              )}
              data-testid="agent-spend"
              title="Approximate: every session on this agent's board, at known model prices."
            >
              {inThisMonth(spendSummary(spend))}
            </p>
          )}
          {spend && !showSpend && (
            <p className="text-xs text-muted-foreground" data-testid="agent-spend">
              Spend shows once this agent&apos;s board is on.
            </p>
          )}
          {spend && showSpend && spend.tasks.status === "ready" && (
            <p
              className="text-xs text-muted-foreground"
              data-testid="agent-spend-coordination"
              title="Approximate: what sessions linked to no task spent this month, such as planning and chat. With the tasks' costs it adds up to the month."
            >
              Coordination: {formatUsd(spend.tasks.coordination_micros ?? 0)}
            </p>
          )}
        </section>
      )}
      {rows.length === 0 && approvals.items.length === 0 ? (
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
        <TaskList
          groups={groups}
          grouping="state"
          doneDays={AGENT_TASKS_DONE_DAYS}
          needsYouLead={
            approvals.items.length > 0
              ? {
                  count: approvals.items.length,
                  content: <AgentSessionApprovalCards approvals={approvals} />,
                }
              : null
          }
          onOpen={openTask}
          context={{ viewerId, requesterOf, extraOf: costOf }}
        />
      )}
    </div>
  );
}

/** A line under the "This month" heading, which already says when. */
function inThisMonth(line: string): string {
  return line.replace(/ this month$/, "");
}

function SectionHeading({ title, count }: { title: string; count: string }) {
  return (
    <h3 className="mb-2 mt-1 flex items-center justify-between text-[11px] font-medium uppercase tracking-wide text-muted-foreground">
      <span>{title}</span>
      <span>{count}</span>
    </h3>
  );
}
