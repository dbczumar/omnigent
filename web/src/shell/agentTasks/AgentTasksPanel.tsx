import { useQuery } from "@tanstack/react-query";
import { ListChecksIcon } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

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
} from "@/lib/omniAgentsApi";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { useViewerId } from "@/hooks/useViewerId";
import { openAgentTask, openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { TaskList, useTaskList } from "@/pages/globalTasks/TaskList";
import { TaskFilterControls } from "@/pages/globalTasks/TaskFilterMenu";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  type FilterKey,
  filterOptions,
  groupTasks,
  needsYouItemCount,
  type TaskFilters,
} from "@/pages/globalTasks/taskGrouping";
import { personName } from "@/projectHome/factoryTicketLabels";
import {
  hideTaskDetail,
  hostTaskDetailInPanel,
  openTask as focusTask,
  showTaskDetail,
  useFocusedTask,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { TaskDetail } from "./TaskDetail";
import { AgentSessionApprovalCards, useAgentSessionApprovals } from "./AgentSessionApprovals";
import { useBoardAgent } from "./useBoardAgent";
import { retryTransientErrors } from "@/lib/queryRetry";

/** The Filter menu's facets here: the list is already one agent's, under Mine or All. */
const AGENT_PANEL_FILTER_KEYS: FilterKey[] = ["category", "label"];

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
  // Stalled tasks are Needs you rows too, as the panel lists them.
  const questions = useMemo(() => needsYouItemCount(data?.data ?? [], data?.recovery_asks), [data]);
  return questions + approvals.count;
}

/**
 * The Tasks tab in an agent's chat: the Tasks page's list, filtered to the agent, under its
 * own Mine / From my projects / All control and the month's activity. Opening a task shows
 * its detail here and focuses the chat on it.
 */
export function AgentTasksPanel({
  projectId,
  conversationId,
  shown = true,
}: {
  projectId: string;
  /**
   * The chat this panel sits beside. Without one, a task opens in the viewer's thread with
   * its agent, as from the Tasks page; a task on a board with no agent opens on that board.
   */
  conversationId: string | null;
  /** False while the panel is mounted but out of sight, as in a collapsed or phone-hidden rail. */
  shown?: boolean;
}) {
  const focused = useFocusedTask(conversationId);
  const detailShown = useTaskDetailShown(conversationId);
  // The panel shows the detail itself while it is on screen, so the chat's tray dialog stands down.
  useEffect(
    () => (conversationId && shown ? hostTaskDetailInPanel(conversationId) : undefined),
    [conversationId, shown],
  );
  // Hiding the panel, as closing the phone Tasks drawer does, closes the detail it showed rather
  // than handing it to the tray's dialog, so one close gets back to the chat.
  const wasShown = useRef(shown);
  useEffect(() => {
    if (wasShown.current && !shown && conversationId) hideTaskDetail(conversationId);
    wasShown.current = shown;
  }, [conversationId, shown]);
  // Kept here, above the list, so the filter survives opening a task and coming back.
  const [picked, setPicked] = useState<AgentTaskFilter>("mine");
  const [taskFilters, setTaskFilters] = useState<TaskFilters>(EMPTY_TASK_FILTERS);
  // Categories and labels are one board's, so another agent starts unfiltered.
  const [filtersBoard, setFiltersBoard] = useState(projectId);
  if (filtersBoard !== projectId) {
    setFiltersBoard(projectId);
    setTaskFilters(EMPTY_TASK_FILTERS);
  }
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
      taskFilters={taskFilters}
      onTaskFilters={setTaskFilters}
    />
  );
}

function AgentTaskList({
  projectId,
  conversationId,
  picked,
  onPick,
  taskFilters,
  onTaskFilters,
}: {
  projectId: string;
  conversationId: string | null;
  picked: AgentTaskFilter;
  onPick: (filter: AgentTaskFilter) => void;
  taskFilters: TaskFilters;
  onTaskFilters: (filters: TaskFilters) => void;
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
  // Held here so the menu counts Done only while the list shows it, as the Tasks page does.
  const [doneOpen, setDoneOpen] = useState(false);
  const options = useMemo(() => filterOptions(rows, { doneOpen }), [rows, doneOpen]);
  const filtered = useMemo(() => applyTaskFilters(rows, taskFilters), [rows, taskFilters]);
  const groups = useMemo(
    () => groupTasks(filtered, "state", data?.recovery_asks),
    [filtered, data?.recovery_asks],
  );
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
    } else if (agent && task.project_id === projectId) {
      // The agent's task opens in the viewer's thread with it, as from the Tasks page. Where
      // that thread can't be read, it opens beside this chat, or on the board with no chat.
      const ref = {
        projectId: task.project_id,
        ticketId: task.id,
        number: task.number ?? null,
        title: task.title,
      };
      openAgentTask({ id: agent.id, name: agentName }, ref, navigate, conversationId).catch(() => {
        if (conversationId) {
          focusTask(conversationId, ref);
          showTaskDetail(conversationId);
        } else if (task.number != null) {
          navigate(`/projects/${task.project_id}/T-${task.number}`);
        }
      });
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

  const showBar =
    filters.length > 0 ? (
      <div
        role="group"
        aria-label="Show tasks"
        className="flex gap-1"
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
  const showTaskFilters =
    rows.length > 0 || AGENT_PANEL_FILTER_KEYS.some((key) => taskFilters[key].length > 0);
  const filterBar = (showBar || showTaskFilters) && (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      {showBar}
      {showTaskFilters && (
        <TaskFilterControls
          keys={AGENT_PANEL_FILTER_KEYS}
          filters={taskFilters}
          options={options}
          onChange={onTaskFilters}
          idPrefix="agent-tasks"
        />
      )}
    </div>
  );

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
      {rows.length === 0 && approvals.count === 0 ? (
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
      ) : filtered.length === 0 && approvals.count === 0 ? (
        <p className="text-sm text-muted-foreground" data-testid="agent-tasks-none-match">
          No tasks match these filters
        </p>
      ) : (
        <TaskList
          groups={groups}
          grouping="state"
          doneDays={AGENT_TASKS_DONE_DAYS}
          doneFold={{ open: doneOpen, onOpenChange: setDoneOpen }}
          needsYouLead={
            approvals.count > 0
              ? {
                  count: approvals.count,
                  content: <AgentSessionApprovalCards approvals={approvals} />,
                }
              : null
          }
          onOpen={openTask}
          context={{ viewerId, requesterOf, extraOf: costOf, listAgentId: projectId }}
        />
      )}
    </div>
  );
}
