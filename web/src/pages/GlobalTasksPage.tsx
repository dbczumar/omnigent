import { useQuery } from "@tanstack/react-query";
import { AlertTriangleIcon, ChevronDownIcon, SearchIcon, TargetIcon } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import {
  PAGE_COLUMN_PADDING,
  PAGE_LIST_MAX_WIDTH,
  PageHeader,
  PageHeaderNewButton,
} from "@/components/PageHeader";
import { PageScroll } from "@/components/PageScroll";
import { GoalChip } from "@/components/omniAgents/GoalChip";
import { GlobalGoalsTab } from "@/components/omniAgents/GlobalGoalsTab";
import { PendingDeletionsSection } from "@/components/omniAgents/PendingDeletionsSection";
import { SystemicBlockersBanner } from "@/components/omniAgents/SystemicBlockersBanner";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { useGlobalGoals } from "@/hooks/useGoals";
import { useBulkUnblock, useNeedsYouFeed } from "@/hooks/useNeedsYou";
import { useViewerId } from "@/hooks/useViewerId";
import { useDocumentTitle } from "@/lib/documentTitle";
import { type GlobalTask, TASKS_DONE_DAYS, type TaskShow } from "@/lib/globalTasksApi";
import { collapseSystemicBlockers } from "@/lib/needsYouApi";
import { listOmniAgents, OMNI_AGENTS_QUERY_KEY } from "@/lib/omniAgentsApi";
import { useNavigate, useSearchParams } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { type CreatedTask, NewTaskDialog } from "@/pages/globalTasks/NewTaskDialog";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { PHONE_TAP_HEIGHT, TaskFilterControls } from "@/pages/globalTasks/TaskFilterMenu";
import { TaskList, useTaskList } from "@/pages/globalTasks/TaskList";
import { TaskSortMenu, useTaskSort } from "@/pages/globalTasks/TaskSortMenu";
import { TaskDisplayMenu, TaskShowMenu } from "@/pages/globalTasks/TaskToolbar";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  FILTER_KEYS,
  filterOptions,
  type GroupBy,
  groupTasks,
  hasProject,
  type TaskFilters,
  type TaskGroups,
} from "@/pages/globalTasks/taskGrouping";

type GlobalTasksSubtab = "tasks" | "goals";

/**
 * The global Tasks & Goals page: every task you can see across agents with
 * Needs you on top, systemic failures collapsed into one bulk-unblock banner,
 * and a segmented `Tasks | Goals` view.
 */
export function GlobalTasksPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialTab: GlobalTasksSubtab = searchParams.get("tab") === "goals" ? "goals" : "tasks";
  const initialGoal = searchParams.get("goal") || null;

  const [subtab, setSubtab] = useState<GlobalTasksSubtab>(initialTab);
  useDocumentTitle(subtab === "goals" ? "Goals" : "Tasks");
  const navigate = useNavigate();
  const [show, setShow] = useState<TaskShow>("mine");
  const [doneOpen, setDoneOpen] = useState(false);
  const [groupBy, setGroupBy] = useState<GroupBy>("state");
  const [sort, setSort] = useTaskSort();
  const [filters, setFilters] = useState<TaskFilters>({
    ...EMPTY_TASK_FILTERS,
    goal: initialGoal,
  });
  const [search, setSearch] = useState("");
  const [newOpen, setNewOpen] = useState(false);
  const [fresh, setFresh] = useState<CreatedTask | null>(null);
  const [lit, setLit] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);

  const viewerId = useViewerId();
  const goalsQuery = useGlobalGoals({ status: "active" });
  const activeGoals = useMemo(() => goalsQuery.data ?? [], [goalsQuery.data]);
  const agentsQuery = useQuery({
    queryKey: OMNI_AGENTS_QUERY_KEY,
    queryFn: ({ signal }) => listOmniAgents(signal),
  });
  const agentOptions = useMemo(
    () => (agentsQuery.data ?? []).map((agent) => ({ id: agent.id, name: agent.name })),
    [agentsQuery.data],
  );

  const tasks = useTaskList({ show, doneDays: TASKS_DONE_DAYS, goalId: filters.goal });
  const needsYouFeed = useNeedsYouFeed();
  const bulkUnblock = useBulkUnblock();

  const rows = useMemo(() => tasks.data?.data ?? [], [tasks.data]);
  const { blockers: systemicBlockers, hiddenTaskIds } = useMemo(
    () => collapseSystemicBlockers(rows, needsYouFeed.data?.systemic_banners),
    [rows, needsYouFeed.data?.systemic_banners],
  );

  const options = useMemo(() => filterOptions(rows, { doneOpen }), [rows, doneOpen]);
  const goalFilterChoices = useMemo(() => {
    const map = new Map<string, string>();
    for (const g of activeGoals) map.set(g.id, g.title);
    for (const opt of options.goal) {
      if (!map.has(opt.value)) map.set(opt.value, opt.label);
    }
    return [...map.entries()]
      .map(([id, title]) => ({ id, title }))
      .sort((a, b) => a.title.localeCompare(b.title));
  }, [activeGoals, options.goal]);

  const selectedGoalTitle = useMemo(() => {
    if (!filters.goal) return null;
    return goalFilterChoices.find((g) => g.id === filters.goal)?.title ?? filters.goal;
  }, [filters.goal, goalFilterChoices]);

  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase();
    const matching = applyTaskFilters(rows, filters);
    return query ? matching.filter((task) => task.title.toLowerCase().includes(query)) : matching;
  }, [rows, filters, search]);

  const hasProjects = useMemo(() => rows.some(hasProject), [rows]);
  const grouping: GroupBy = groupBy === "project" && !hasProjects ? "state" : groupBy;
  const groups = useMemo(
    () =>
      leadWith(groupTasks(filtered, grouping, tasks.data?.recovery_asks, sort), fresh?.ticket.id),
    [filtered, grouping, sort, fresh, tasks.data?.recovery_asks],
  );

  const rowsRef = useRef(rows);
  rowsRef.current = rows;
  const scrolledTo = useRef<string | null>(null);
  const freshListed = fresh !== null && filtered.some((task) => task.id === fresh.ticket.id);
  useEffect(() => {
    if (!fresh || !freshListed || scrolledTo.current === fresh.ticket.id) return;
    const id = fresh.ticket.id;
    scrolledTo.current = id;
    document
      .querySelector(`[data-testid="global-task-${CSS.escape(id)}"]`)
      ?.scrollIntoView?.({ block: "center", behavior: "smooth" });
    setLit(id);
    const timer = window.setTimeout(
      () => setLit((current) => (current === id ? null : current)),
      4000,
    );
    return () => window.clearTimeout(timer);
  }, [fresh, freshListed]);

  const switchSubtab = (next: GlobalTasksSubtab, goalId?: string | null) => {
    setSubtab(next);
    const nextParams = new URLSearchParams(searchParams);
    if (next === "goals") {
      setFilters((prev) => (prev.goal === null ? prev : { ...prev, goal: null }));
      nextParams.set("tab", "goals");
      nextParams.delete("goal");
    } else {
      nextParams.delete("tab");
      if (goalId !== undefined) {
        setFilters((prev) => ({ ...prev, goal: goalId }));
        if (goalId) nextParams.set("goal", goalId);
        else nextParams.delete("goal");
      }
    }
    setSearchParams(nextParams, { replace: true });
  };

  const setGoalFilter = (goalId: string | null) => {
    setFilters((prev) => ({ ...prev, goal: goalId }));
    const nextParams = new URLSearchParams(searchParams);
    if (goalId) nextParams.set("goal", goalId);
    else nextParams.delete("goal");
    setSearchParams(nextParams, { replace: true });
  };

  const open = (task: GlobalTask) => void openGlobalTask(task, navigate);

  const created = (task: CreatedTask) => {
    setFresh(task);
    toast.success(`Task sent to ${task.assigneeName}`, {
      action: {
        label: "Open",
        onClick: () => {
          const row = rowsRef.current.find((item) => item.id === task.ticket.id);
          void openGlobalTask(
            row ??
              ({
                id: task.ticket.id,
                number: task.ticket.number ?? null,
                project_id: task.projectId,
                title: task.ticket.title,
                agent_id: task.agentId ?? null,
              } as GlobalTask),
            navigate,
          );
        },
      },
    });
  };

  return (
    <PageScroll
      maxWidthClassName={PAGE_LIST_MAX_WIDTH}
      className="[scrollbar-gutter:stable]"
      contentClassName={PAGE_COLUMN_PADDING}
    >
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <PageHeader
            title={subtab === "goals" ? "Goals" : "Tasks"}
            subtitle={
              subtab === "goals"
                ? "Persistent outcomes that keep your agents grounded. Tasks and projects map here."
                : "Work across your agents, what needs you, and which goal each task serves."
            }
          />
          <div
            role="tablist"
            aria-label="Tasks and Goals"
            className="inline-flex items-center rounded-lg border border-border bg-muted/40 p-0.5"
          >
            <button
              type="button"
              role="tab"
              aria-selected={subtab === "tasks"}
              data-testid="global-subtab-tasks"
              onClick={() => switchSubtab("tasks")}
              className={cn(
                "inline-flex min-h-[44px] items-center rounded-md px-3 text-sm font-medium transition-colors sm:min-h-0 sm:py-1",
                subtab === "tasks"
                  ? "bg-background text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              Tasks
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={subtab === "goals"}
              data-testid="global-subtab-goals"
              onClick={() => switchSubtab("goals")}
              className={cn(
                "inline-flex min-h-[44px] items-center gap-1.5 rounded-md px-3 text-sm font-medium transition-colors sm:min-h-0 sm:py-1",
                subtab === "goals"
                  ? "bg-background text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <TargetIcon aria-hidden className="size-3.5" />
              <span>Goals</span>
              {activeGoals.length > 0 ? (
                <span className="rounded-full bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">
                  {activeGoals.length}
                </span>
              ) : null}
            </button>
          </div>
        </div>
        {subtab === "tasks" ? (
          <PageHeaderNewButton
            componentId="global-tasks.new"
            data-testid="global-tasks-new"
            onClick={() => setNewOpen(true)}
          >
            New task
          </PageHeaderNewButton>
        ) : null}
      </div>

      {subtab === "goals" ? (
        <GlobalGoalsTab
          agents={agentOptions}
          onViewTasks={(goalId) => switchSubtab("tasks", goalId)}
        />
      ) : (
        <>
          <PendingDeletionsSection className="mb-4" />
          {systemicBlockers.length > 0 ? (
            <div className="mb-4">
              <SystemicBlockersBanner
                blockers={systemicBlockers}
                onUnblock={(blocker) => bulkUnblock.mutateAsync(blocker)}
              />
            </div>
          ) : null}

          <div className="relative mb-4">
            <SearchIcon className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search tasks…"
              aria-label="Search tasks"
              componentId="global-tasks.search"
              data-testid="global-tasks-search"
              className={cn("pl-9", PHONE_TAP_HEIGHT)}
            />
          </div>

          <div className="mb-4 flex flex-wrap items-center gap-2">
            <TaskShowMenu show={show} onChange={setShow} />

            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="outline"
                  size="sm"
                  className={PHONE_TAP_HEIGHT}
                  componentId="global-tasks.goal-filter"
                  data-testid="global-tasks-goal-filter"
                >
                  <span className="text-muted-foreground">Goal:</span>
                  <span className="max-w-[11rem] truncate">{selectedGoalTitle ?? "All goals"}</span>
                  <ChevronDownIcon className="size-3.5" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start">
                <DropdownMenuRadioGroup
                  value={filters.goal ?? "__all__"}
                  onValueChange={(value) => setGoalFilter(value === "__all__" ? null : value)}
                >
                  <DropdownMenuRadioItem
                    value="__all__"
                    className="mobile-touch-target"
                    data-testid="global-tasks-goal-all"
                  >
                    All goals
                  </DropdownMenuRadioItem>
                  {goalFilterChoices.map((goal) => (
                    <DropdownMenuRadioItem
                      key={goal.id}
                      value={goal.id}
                      className="mobile-touch-target"
                      data-testid={`global-tasks-goal-${goal.id}`}
                    >
                      {goal.title}
                    </DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
              </DropdownMenuContent>
            </DropdownMenu>

            <TaskFilterControls
              keys={FILTER_KEYS}
              filters={filters}
              options={options}
              onChange={setFilters}
            />
            <TaskSortMenu sort={sort} onSortChange={setSort} className={PHONE_TAP_HEIGHT} />
            <div className="ml-auto">
              <TaskDisplayMenu
                grouping={grouping}
                hasProjects={hasProjects}
                onGrouping={setGroupBy}
              />
            </div>
          </div>

          {selectedGoalTitle ? (
            <div className="mb-4 flex items-center gap-2">
              <GoalChip title={selectedGoalTitle} active onClear={() => setGoalFilter(null)} />
            </div>
          ) : null}

          {tasks.isError && !retrying ? (
            <div
              role="alert"
              className="flex items-center justify-between gap-3 rounded-lg border border-destructive/30 bg-destructive/5 px-4 py-3 text-sm"
            >
              <div className="flex items-center gap-2 text-destructive">
                <AlertTriangleIcon className="size-4 shrink-0" />
                <span>Could not load tasks.</span>
              </div>
              <Button
                variant="outline"
                size="sm"
                className={PHONE_TAP_HEIGHT}
                onClick={async () => {
                  setRetrying(true);
                  try {
                    await tasks.refetch();
                  } finally {
                    setRetrying(false);
                  }
                }}
              >
                Retry
              </Button>
            </div>
          ) : tasks.isLoading || retrying ? (
            <div className="py-6 text-sm text-muted-foreground">Loading tasks…</div>
          ) : (
            <TaskList
              groups={groups}
              grouping={grouping}
              lit={lit}
              onOpen={open}
              context={{ viewerId }}
              doneFold={{ open: doneOpen, onOpenChange: setDoneOpen }}
              hiddenTaskIds={hiddenTaskIds}
            />
          )}

          <NewTaskDialog
            open={newOpen}
            onOpenChange={setNewOpen}
            projects={tasks.data?.projects ?? []}
            agents={tasks.data?.agents ?? []}
            onCreated={created}
          />
        </>
      )}
    </PageScroll>
  );
}

/** Moves a newly filed task to the top of its group so the person immediately sees it. */
function leadWith(groups: TaskGroups, taskId: string | undefined): TaskGroups {
  if (!taskId) return groups;
  const move = (list: GlobalTask[]) => {
    const index = list.findIndex((item) => item.id === taskId);
    if (index <= 0) return list;
    return [list[index], ...list.slice(0, index), ...list.slice(index + 1)];
  };
  return {
    ...groups,
    needsYou: move(groups.needsYou),
    active: groups.active.map((group) => ({ ...group, tasks: move(group.tasks) })),
    done: move(groups.done),
  };
}
