import { useQuery } from "@tanstack/react-query";
import { ListChecksIcon } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import {
  agentBoardScope,
  type AgentTaskFilter,
  type GlobalTask,
  type TaskListScope,
  TASKS_DONE_DAYS,
  type TaskShow,
} from "@/lib/globalTasksApi";
import {
  formatUsd,
  paidByLine,
  getOmniAgentSpend,
  omniAgentSpendQueryKey,
} from "@/lib/omniAgentsApi";
import { useNavigate } from "@/lib/routing";
import { useViewerId } from "@/hooks/useViewerId";
import { useTaskChatTask } from "@/hooks/useIsOmniAgentThread";
import { openAgentTask, openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { TaskList, useTaskList } from "@/pages/globalTasks/TaskList";
import { TaskSortMenu, useTaskSort } from "@/pages/globalTasks/TaskSortMenu";
import { PHONE_TAP_HEIGHT, TaskFilterControls } from "@/pages/globalTasks/TaskFilterMenu";
import { TaskDisplayMenu, TaskShowMenu } from "@/pages/globalTasks/TaskToolbar";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  FILTER_KEYS,
  type FilterKey,
  filterOptions,
  type GroupBy,
  groupTasks,
  hasProject,
  needsYouItemCount,
  type TaskFilters,
} from "@/pages/globalTasks/taskGrouping";
import { personName } from "@/projectHome/factoryTicketLabels";
import {
  backFromTaskDetail,
  clearNextAgentThreadFocus,
  focusNextAgentThread,
  hostTaskDetailInPanel,
  openTask as focusTask,
  openTaskFromTask,
  showTaskDetail,
  useFocusedTask,
  useNextAgentThreadFocus,
  useTaskBackTarget,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { TaskDetail } from "./TaskDetail";
import { AgentSessionApprovalCards, useAgentSessionApprovals } from "./AgentSessionApprovals";
import { useBoardAgent } from "./useBoardAgent";
import { retryTransientErrors } from "@/lib/queryRetry";

/** The Filter menu's facets on an agent's own list; Omni's spans agents, as the Tasks page does. */
const AGENT_PANEL_FILTER_KEYS: FilterKey[] = ["category", "label", "source"];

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

/** How the panel's list is shown; kept above the list so it survives opening a task. */
interface AgentTaskView {
  show: TaskShow;
  filters: TaskFilters;
  grouping: GroupBy;
}

const DEFAULT_AGENT_TASK_VIEW: AgentTaskView = {
  show: "mine",
  filters: EMPTY_TASK_FILTERS,
  grouping: "state",
};

/**
 * What the panel reads under *show*. Omni's Mine is its board's central list, the Tasks
 * page's Mine, so its Everything I can see is the Tasks page's too.
 */
export function agentPanelScope(projectId: string, isOmni: boolean, show: TaskShow): TaskListScope {
  if (isOmni) {
    return show === "all"
      ? { show: "all", doneDays: TASKS_DONE_DAYS }
      : agentBoardScope(projectId, "all");
  }
  return agentBoardScope(projectId, show);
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
 * The Tasks tab in an agent's chat: the Tasks page's list and its Show, Filter, Sort and
 * Display row, filtered to the agent. Opening a task shows its detail here and focuses the chat on it.
 */
export function AgentTasksPanel({
  projectId,
  conversationId,
  shown = true,
  onCloseToChat,
}: {
  projectId: string;
  /**
   * The chat this panel sits beside. Without one, a task opens in the viewer's thread with
   * its agent, as from the Tasks page; a task on a board with no agent opens on that board.
   */
  conversationId: string | null;
  /** False while the panel is mounted but out of sight, as in a collapsed or phone-hidden rail. */
  shown?: boolean;
  /**
   * Closes the panel over the chat, as the phone's sheet. Given, back from the task the chat
   * is about goes to the chat, not to the list.
   */
  onCloseToChat?: () => void;
}) {
  const focused = useFocusedTask(conversationId);
  const detailShown = useTaskDetailShown(conversationId);
  const backTarget = useTaskBackTarget(conversationId);
  const taskChat = useTaskChatTask(conversationId);
  // Before the viewer has a thread with the agent, the task that thread will open on is shown
  // here, so opening the agent on a task waiting for them shows it without a chat.
  const landingAgentId = useBoardAgent(projectId)?.id ?? null;
  const pending = useNextAgentThreadFocus(conversationId ? null : landingAgentId);
  // The panel shows the detail itself while it is on screen, so the chat's tray dialog stands down.
  useEffect(
    () => (conversationId && shown ? hostTaskDetailInPanel(conversationId) : undefined),
    [conversationId, shown],
  );
  // Kept here, above the list, so the view survives opening a task and coming back.
  const [view, setView] = useState<AgentTaskView>(DEFAULT_AGENT_TASK_VIEW);
  // Categories and labels are one board's, so another agent starts unfiltered.
  const [filtersBoard, setFiltersBoard] = useState(projectId);
  if (filtersBoard !== projectId) {
    setFiltersBoard(projectId);
    setView((current) => ({ ...current, filters: EMPTY_TASK_FILTERS }));
  }
  if (conversationId && focused && detailShown) {
    const backToChat =
      onCloseToChat !== undefined && !backTarget && taskChat?.ticketId === focused.ticketId;
    return (
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden"
        data-testid="agent-task-detail-panel"
      >
        <TaskDetail
          key={`${focused.projectId}:${focused.ticketId}`}
          projectId={focused.projectId}
          ticketId={focused.ticketId}
          onBack={() => {
            backFromTaskDetail(conversationId);
            if (backToChat) onCloseToChat();
          }}
          backLabel={backToChat ? "Chat" : backTarget?.title}
          onOpenTask={(task) => openTaskFromTask(conversationId, task)}
        />
      </div>
    );
  }
  if (!conversationId && landingAgentId && pending) {
    return (
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden"
        data-testid="agent-task-detail-panel"
      >
        <TaskDetail
          key={`${pending.projectId}:${pending.ticketId}`}
          projectId={pending.projectId}
          ticketId={pending.ticketId}
          onBack={() => clearNextAgentThreadFocus(landingAgentId)}
          onOpenTask={(task) => focusNextAgentThread(landingAgentId, task)}
        />
      </div>
    );
  }
  return (
    <AgentTaskList
      projectId={projectId}
      conversationId={conversationId}
      view={view}
      onView={(change) => setView((current) => ({ ...current, ...change }))}
    />
  );
}

function AgentTaskList({
  projectId,
  conversationId,
  view,
  onView,
}: {
  projectId: string;
  conversationId: string | null;
  view: AgentTaskView;
  onView: (change: Partial<AgentTaskView>) => void;
}) {
  const navigate = useNavigate();
  const agent = useBoardAgent(projectId) ?? null;
  const isOmni = agent?.builtin === "omni";
  const { show, filters: taskFilters } = view;
  const { data, error, isLoading } = useTaskList(agentPanelScope(projectId, isOmni, show));
  const spend = useAgentSpend(projectId).data;
  const agentName = agent?.name ?? null;
  const viewerId = useViewerId();
  // Omni's lists read as the Tasks page's, which names no requester either.
  const requesterOf = (task: GlobalTask): string | null => {
    if (show !== "all" || isOmni || !task.requested_by) return null;
    return task.requested_by === viewerId ? "you" : personName(task.requested_by);
  };
  const rows = useMemo(() => data?.data ?? [], [data]);
  const filterKeys = isOmni ? FILTER_KEYS : AGENT_PANEL_FILTER_KEYS;
  // Held here so the menu counts Done only while the list shows it, as the Tasks page does.
  const [doneOpen, setDoneOpen] = useState(false);
  const options = useMemo(() => filterOptions(rows, { doneOpen }), [rows, doneOpen]);
  const filtered = useMemo(() => applyTaskFilters(rows, taskFilters), [rows, taskFilters]);
  const [sort, setSort] = useTaskSort();
  const hasProjects = useMemo(() => rows.some(hasProject), [rows]);
  const grouping: GroupBy = view.grouping === "project" && !hasProjects ? "state" : view.grouping;
  const groups = useMemo(
    () => groupTasks(filtered, grouping, data?.recovery_asks, sort),
    [filtered, grouping, data?.recovery_asks, sort],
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
    if (task.via || (isOmni && task.project_id !== projectId)) {
      // Another agent owns it, so it opens in the viewer's thread with that agent, as from
      // the Tasks page; Omni's Everything I can see is that page's list, with no "via".
      void openGlobalTask(task, navigate);
    } else if (agent && task.project_id === projectId) {
      // The agent's task opens beside this chat, which stays put, or in the viewer's thread with
      // it when this chat isn't one of theirs. Where that can't be read, it opens beside this
      // chat, or on the board with no chat.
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

  const showTaskFilters = rows.length > 0 || filterKeys.some((key) => taskFilters[key].length > 0);
  const filterBar = (
    <div className="mb-3 flex flex-wrap items-center gap-2" data-testid="agent-task-toolbar">
      <TaskShowMenu
        show={show}
        onChange={(next) => onView({ show: next })}
        idPrefix="agent-tasks"
        narrow
      />
      {showTaskFilters && (
        <TaskFilterControls
          keys={filterKeys}
          filters={taskFilters}
          options={options}
          onChange={(next) => onView({ filters: next })}
          idPrefix="agent-tasks"
        />
      )}
      {rows.length > 0 && (
        <TaskSortMenu sort={sort} onSortChange={setSort} className={PHONE_TAP_HEIGHT} />
      )}
      <div className="ml-auto">
        <TaskDisplayMenu
          grouping={grouping}
          onGrouping={(next) => onView({ grouping: next })}
          hasProjects={hasProjects}
          idPrefix="agent-tasks"
        />
      </div>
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
          {show === "mine" ? (
            <>
              <p className="text-ui font-medium">
                {agent?.builtin === "omni" ? "Nothing yet." : "No tasks yet"}
              </p>
              <p className="max-w-64 text-sm text-muted-foreground">
                Ask {agentName ?? "the agent"} for something and it shows up here.
              </p>
            </>
          ) : (
            <p className="text-ui font-medium">No tasks</p>
          )}
        </div>
      ) : filtered.length === 0 && approvals.count === 0 ? (
        <p className="text-sm text-muted-foreground" data-testid="agent-tasks-none-match">
          No tasks match these filters
        </p>
      ) : (
        <TaskList
          groups={groups}
          grouping={grouping}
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
          context={{ viewerId, requesterOf, extraOf: costOf }}
        />
      )}
    </div>
  );
}
