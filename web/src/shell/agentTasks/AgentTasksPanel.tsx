// Agent right panel & mobile sheet: pinned Goals directly above Tasks, click a
// goal to filter tasks, systemic blockers collapsed into one bulk-unblock banner.

import { useMemo, useState } from "react";

import { AgentGoalsSection } from "@/components/omniAgents/AgentGoalsSection";
import { GoalChip } from "@/components/omniAgents/GoalChip";
import { SystemicBlockersBanner } from "@/components/omniAgents/SystemicBlockersBanner";
import { useAgentGoals } from "@/hooks/useGoals";
import { useBulkUnblock, useNeedsYouFeed } from "@/hooks/useNeedsYou";
import { useViewerId } from "@/hooks/useViewerId";
import {
  agentBoardScope,
  type AgentTaskFilter,
  type GlobalTask,
  TASKS_DONE_DAYS,
  type TaskListScope,
  type TaskShow,
} from "@/lib/globalTasksApi";
import { collapseSystemicBlockers } from "@/lib/needsYouApi";
import { useNavigate } from "@/lib/routing";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { PHONE_TAP_HEIGHT, TaskFilterControls } from "@/pages/globalTasks/TaskFilterMenu";
import { TaskList, useTaskList } from "@/pages/globalTasks/TaskList";
import { TaskSortMenu, useTaskSort } from "@/pages/globalTasks/TaskSortMenu";
import { TaskDisplayMenu, TaskShowMenu } from "@/pages/globalTasks/TaskToolbar";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  type FilterKey,
  filterOptions,
  type GroupBy,
  groupTasks,
  hasProject,
  needsYouItemCount,
  type TaskFilters,
} from "@/pages/globalTasks/taskGrouping";

const AGENT_PANEL_FILTER_KEYS: FilterKey[] = ["category", "label", "source"];

export function useAgentTasks(projectId: string | null, filter: AgentTaskFilter = "mine") {
  return useTaskList(projectId == null ? null : agentBoardScope(projectId, filter));
}

export function agentPanelScope(projectId: string, isOmni: boolean, show: TaskShow): TaskListScope {
  if (isOmni) {
    return show === "all"
      ? { show: "all", doneDays: TASKS_DONE_DAYS }
      : agentBoardScope(projectId, "all");
  }
  return agentBoardScope(projectId, show);
}

export function useAgentTasksWaitingCount(projectId: string | null): number {
  const { data } = useAgentTasks(projectId);
  return useMemo(() => needsYouItemCount(data?.data ?? [], data?.recovery_asks), [data]);
}

export interface AgentTasksPanelProps {
  agentId: string;
  projectId: string;
  isOmni?: boolean;
  /** Opens a task in place (side detail or phone sheet) without hijacking the chat. */
  onOpenTask?: (task: GlobalTask) => void;
}

export function AgentTasksPanel({
  agentId,
  projectId,
  isOmni = false,
  onOpenTask,
}: AgentTasksPanelProps) {
  const navigate = useNavigate();
  const viewerId = useViewerId();
  const [show, setShow] = useState<TaskShow>("mine");
  const [doneOpen, setDoneOpen] = useState(false);
  const [grouping, setGrouping] = useState<GroupBy>("state");
  const [sort, setSort] = useTaskSort();
  const [filters, setFilters] = useState<TaskFilters>(EMPTY_TASK_FILTERS);

  const scope = useMemo(() => {
    const base = agentPanelScope(projectId, isOmni, show);
    return filters.goal ? { ...base, goalId: filters.goal } : base;
  }, [projectId, isOmni, show, filters.goal]);

  const tasks = useTaskList(scope);
  const goalsQuery = useAgentGoals(agentId);
  const needsYouFeed = useNeedsYouFeed();
  const bulkUnblock = useBulkUnblock();

  const rows = useMemo(() => tasks.data?.data ?? [], [tasks.data]);
  const { blockers: systemicBlockers, hiddenTaskIds } = useMemo(
    () => collapseSystemicBlockers(rows, needsYouFeed.data?.systemic_banners),
    [rows, needsYouFeed.data?.systemic_banners],
  );

  const selectedGoalTitle = useMemo(() => {
    if (!filters.goal) return null;
    const match = (goalsQuery.data ?? []).find((g) => g.id === filters.goal);
    return match?.title ?? filters.goal;
  }, [filters.goal, goalsQuery.data]);

  const options = useMemo(() => filterOptions(rows, { doneOpen }), [rows, doneOpen]);
  const filtered = useMemo(() => applyTaskFilters(rows, filters), [rows, filters]);
  const hasProjects = useMemo(() => rows.some(hasProject), [rows]);
  const effectiveGrouping: GroupBy = grouping === "project" && !hasProjects ? "state" : grouping;
  const groups = useMemo(
    () => groupTasks(filtered, effectiveGrouping, tasks.data?.recovery_asks, sort),
    [filtered, effectiveGrouping, tasks.data?.recovery_asks, sort],
  );

  const handleOpen = (task: GlobalTask) => {
    if (onOpenTask) {
      onOpenTask(task);
      return;
    }
    void openGlobalTask(task, navigate);
  };

  return (
    <div className="flex flex-col gap-4 p-3" data-testid="agent-tasks-panel">
      <AgentGoalsSection
        agentId={agentId}
        selectedGoalId={filters.goal}
        onSelectGoal={(goalId) => setFilters((prev) => ({ ...prev, goal: goalId }))}
      />

      <div className="border-t border-border/60 pt-3">
        {systemicBlockers.length > 0 ? (
          <div className="mb-3">
            <SystemicBlockersBanner
              blockers={systemicBlockers}
              onUnblock={(blocker) => bulkUnblock.mutateAsync(blocker)}
            />
          </div>
        ) : null}

        <div className="mb-3 flex flex-wrap items-center gap-1.5">
          <TaskShowMenu show={show} onChange={setShow} idPrefix="agent-tasks" narrow />
          <TaskFilterControls
            keys={AGENT_PANEL_FILTER_KEYS}
            filters={filters}
            options={options}
            onChange={setFilters}
            idPrefix="agent-tasks"
          />
          <TaskSortMenu sort={sort} onSortChange={setSort} className={PHONE_TAP_HEIGHT} />
          <div className="ml-auto">
            <TaskDisplayMenu
              grouping={effectiveGrouping}
              hasProjects={hasProjects}
              onGrouping={setGrouping}
              idPrefix="agent-tasks"
            />
          </div>
        </div>

        {selectedGoalTitle ? (
          <div className="mb-3">
            <GoalChip
              title={selectedGoalTitle}
              active
              onClear={() => setFilters((prev) => ({ ...prev, goal: null }))}
            />
          </div>
        ) : null}

        {tasks.isError ? (
          <div
            role="alert"
            className="flex items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2.5 text-sm"
          >
            <span className="text-destructive">Could not load tasks.</span>
            <button
              type="button"
              className="min-h-[44px] rounded-md border border-border px-2.5 text-xs font-medium text-foreground hover:bg-muted sm:min-h-0 sm:py-1"
              onClick={() => void tasks.refetch()}
            >
              Retry
            </button>
          </div>
        ) : tasks.isLoading ? (
          <div className="py-4 text-sm text-muted-foreground">Loading tasks…</div>
        ) : (
          <TaskList
            groups={groups}
            grouping={effectiveGrouping}
            onOpen={handleOpen}
            context={{ viewerId }}
            doneFold={{ open: doneOpen, onOpenChange: setDoneOpen }}
            hiddenTaskIds={hiddenTaskIds}
          />
        )}
      </div>
    </div>
  );
}
