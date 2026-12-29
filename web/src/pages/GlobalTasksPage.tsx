import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangleIcon,
  ChevronDownIcon,
  ChevronRightIcon,
  CircleAlertIcon,
  CircleCheckIcon,
  CircleDotIcon,
  CircleIcon,
  CircleXIcon,
  FilterIcon,
  FolderIcon,
  PlusIcon,
  SlidersHorizontalIcon,
  XIcon,
} from "lucide-react";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { PageScroll } from "@/components/PageScroll";
import { UrgentMark } from "@/components/TicketPriority";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useDocumentTitle } from "@/lib/documentTitle";
import {
  type GlobalTask,
  globalTaskKeys,
  approvalWait,
  handOffStatus,
  listGlobalTasks,
  PAUSED_BUDGET_LABEL,
  type TaskShow,
} from "@/lib/globalTasksApi";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { AgentMark } from "@/pages/globalTasks/AgentMark";
import { AnswerInPlace } from "@/pages/globalTasks/AnswerInPlace";
import { type CreatedTask, NewTaskDialog } from "@/pages/globalTasks/NewTaskDialog";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { listedTaskState } from "@/shell/agentTasks/taskState";
import { TASK_LIST_TITLE_CLASS } from "@/shell/agentTasks/taskTitle";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  type FilterKey,
  filterOptions,
  type GroupBy,
  groupTasks,
  hasProject,
  isOverdue,
  NO_PROJECT,
  NOT_STARTED_GROUP,
  type TaskFilters,
  type TaskGroups,
} from "@/pages/globalTasks/taskGrouping";
import { currentBriefWording } from "@/shell/agentTasks/taskBriefWording";

const FILTER_NAMES: Record<FilterKey, string> = {
  project: "Project",
  agent: "Agent",
  state: "State",
  requestedBy: "Requested by",
};

const DONE_WINDOWS = [
  { days: 1, label: "Today" },
  { days: 7, label: "This week" },
  { days: 30, label: "Past 30 days" },
] as const;

function doneHeading(days: number): string {
  if (days === 1) return "Done today";
  if (days === 7) return "Done this week";
  return `Done in the past ${days} days`;
}

/** Phone controls are full 44px tap targets; desktop keeps its compact toolbar. */
const PHONE_TAP_HEIGHT = "max-md:h-11";

/** The desktop agent column fits names up to about this long; longer ones get a tooltip. */
const AGENT_COLUMN_CHARS = 24;

function formatUpdated(updatedAt: number): string | null {
  // updated_at is in seconds.
  const parsed = new Date(updatedAt * 1000);
  if (!updatedAt || Number.isNaN(parsed.getTime())) return null;
  return parsed.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function formatTarget(date: string | null): string | null {
  if (!date) return null;
  const parsed = new Date(`${date}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return date;
  return parsed.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

/** The global Tasks list: every task you can see, one list with filters, Needs you on top. */
export function GlobalTasksPage() {
  useDocumentTitle("Tasks");
  const navigate = useNavigate();
  const [show, setShow] = useState<TaskShow>("mine");
  const [doneDays, setDoneDays] = useState(7);
  const [groupBy, setGroupBy] = useState<GroupBy>("state");
  const [filters, setFilters] = useState<TaskFilters>(EMPTY_TASK_FILTERS);
  const [doneOpen, setDoneOpen] = useState(false);
  const [newOpen, setNewOpen] = useState(false);
  // The task just filed here: it leads its group, and is scrolled to and lit up once listed.
  const [fresh, setFresh] = useState<CreatedTask | null>(null);
  const [lit, setLit] = useState<string | null>(null);
  // Only a Retry the person asked for swaps the error for loading; a background poll doesn't.
  const [retrying, setRetrying] = useState(false);

  const tasks = useQuery({
    queryKey: globalTaskKeys.list(show, doneDays),
    queryFn: ({ signal }) => listGlobalTasks(show, doneDays, signal),
    refetchInterval: 30_000,
  });
  const rows = useMemo(() => tasks.data?.data ?? [], [tasks.data]);
  const options = useMemo(() => filterOptions(rows), [rows]);
  const filtered = useMemo(() => applyTaskFilters(rows, filters), [rows, filters]);
  // Agent tasks belong to agents, not projects, so a list of only those has nothing to
  // group by project.
  const hasProjects = useMemo(() => rows.some(hasProject), [rows]);
  const grouping: GroupBy = groupBy === "project" && !hasProjects ? "state" : groupBy;
  const groups = useMemo(
    () => leadWith(groupTasks(filtered, grouping), fresh?.ticket.id),
    [filtered, grouping, fresh],
  );
  const rowsRef = useRef(rows);
  rowsRef.current = rows;
  // Scrolled to once, when it first lists; a later reload or filter change leaves the page be.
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

  const toggle = (key: FilterKey, value: string) =>
    setFilters((current) => {
      const values = current[key];
      return {
        ...current,
        [key]: values.includes(value) ? values.filter((v) => v !== value) : [...values, value],
      };
    });

  const open = (task: GlobalTask) => void openGlobalTask(task, navigate);

  const created = (task: CreatedTask) => {
    setFresh(task);
    toast.success(`Task sent to ${task.assigneeName}`, {
      action: {
        label: "Open",
        onClick: () => {
          const row = rowsRef.current.find((item) => item.id === task.ticket.id);
          // Not listed (yet, or filtered out): an agent's task still opens in its thread.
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
    <PageScroll maxWidthClassName="max-w-5xl" contentClassName="px-4 md:px-8">
      <div className="mb-6 flex items-start justify-between gap-4">
        <h1 className="text-2xl font-medium">Tasks</h1>
        <Button
          className={cn("shrink-0", PHONE_TAP_HEIGHT)}
          componentId="global-tasks.new"
          data-testid="global-tasks-new"
          onClick={() => setNewOpen(true)}
        >
          <PlusIcon />
          New task
        </Button>
      </div>

      <div className="mb-3 flex flex-wrap items-center gap-2">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="outline"
              size="sm"
              className={PHONE_TAP_HEIGHT}
              componentId="global-tasks.show"
              data-testid="global-tasks-show"
            >
              <span className="text-muted-foreground">Show</span>
              {show === "mine" ? (
                "Mine"
              ) : (
                <>
                  {/* A phone's toolbar keeps one row, so the long name shortens there. */}
                  <span className="max-md:hidden">Everything I can see</span>
                  <span className="md:hidden">All</span>
                </>
              )}
              <ChevronDownIcon className="size-3.5" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuRadioGroup
              value={show}
              onValueChange={(value) => setShow(value as TaskShow)}
            >
              <DropdownMenuRadioItem value="mine">Mine</DropdownMenuRadioItem>
              <DropdownMenuRadioItem value="all">Everything I can see</DropdownMenuRadioItem>
            </DropdownMenuRadioGroup>
          </DropdownMenuContent>
        </DropdownMenu>

        {(Object.keys(FILTER_NAMES) as FilterKey[])
          .filter((key) => filters[key].length > 0)
          .map((key) => (
            <span
              key={key}
              data-testid={`global-tasks-chip-${key}`}
              className={cn(
                "inline-flex h-7 items-center gap-1.5 rounded-md border border-border px-2 text-sm",
                PHONE_TAP_HEIGHT,
              )}
            >
              <span className="text-muted-foreground">{FILTER_NAMES[key]} is</span>
              {filters[key]
                .map(
                  (value) => options[key].find((option) => option.value === value)?.label ?? value,
                )
                .join(", ")}
              <button
                type="button"
                aria-label={`Clear ${FILTER_NAMES[key]} filter`}
                className="text-muted-foreground hover:text-foreground max-md:-mr-2 max-md:flex max-md:size-11 max-md:items-center max-md:justify-center"
                onClick={() => setFilters((current) => ({ ...current, [key]: [] }))}
              >
                <XIcon className="size-3.5" />
              </button>
            </span>
          ))}

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="sm"
              componentId="global-tasks.filter"
              data-testid="global-tasks-filter"
              className={cn(
                "border border-dashed border-border text-muted-foreground",
                PHONE_TAP_HEIGHT,
              )}
            >
              <FilterIcon className="size-3.5" />
              Filter
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {(Object.keys(FILTER_NAMES) as FilterKey[]).map((key) => (
              <DropdownMenuSub key={key}>
                <DropdownMenuSubTrigger data-testid={`global-tasks-filter-${key}`}>
                  {FILTER_NAMES[key]}
                </DropdownMenuSubTrigger>
                <DropdownMenuSubContent>
                  <DropdownMenuLabel>{FILTER_NAMES[key]}</DropdownMenuLabel>
                  {options[key].length === 0 && (
                    <div className="px-2 py-1.5 text-sm text-muted-foreground">Nothing yet</div>
                  )}
                  {options[key].map((option) => (
                    <DropdownMenuCheckboxItem
                      key={option.value}
                      checked={filters[key].includes(option.value)}
                      onSelect={(event) => event.preventDefault()}
                      onCheckedChange={() => toggle(key, option.value)}
                    >
                      {key === "project" && option.value !== NO_PROJECT && (
                        <FolderIcon className="size-4 text-muted-foreground" />
                      )}
                      <span className="flex-1">{option.label}</span>
                      <span className="text-xs text-muted-foreground">{option.count}</span>
                    </DropdownMenuCheckboxItem>
                  ))}
                </DropdownMenuSubContent>
              </DropdownMenuSub>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>

        <div className="ml-auto">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                variant="outline"
                size="sm"
                className={PHONE_TAP_HEIGHT}
                componentId="global-tasks.display"
                data-testid="global-tasks-display"
              >
                <SlidersHorizontalIcon className="size-3.5" />
                Display
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuLabel>Group by</DropdownMenuLabel>
              <DropdownMenuRadioGroup
                value={grouping}
                onValueChange={(value) => setGroupBy(value as GroupBy)}
              >
                <DropdownMenuRadioItem value="state">State</DropdownMenuRadioItem>
                {hasProjects && (
                  <DropdownMenuRadioItem value="project">Project</DropdownMenuRadioItem>
                )}
                <DropdownMenuRadioItem value="agent">Agent</DropdownMenuRadioItem>
              </DropdownMenuRadioGroup>
              <DropdownMenuSeparator />
              <DropdownMenuLabel>Show done tasks from</DropdownMenuLabel>
              <DropdownMenuRadioGroup
                value={String(doneDays)}
                onValueChange={(value) => setDoneDays(Number(value))}
              >
                {DONE_WINDOWS.map((window) => (
                  <DropdownMenuRadioItem key={window.days} value={String(window.days)}>
                    {window.label}
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioGroup>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {tasks.isError && !retrying && (
        <div
          role="alert"
          data-testid="global-tasks-load-error"
          title={tasks.error instanceof Error ? tasks.error.message : undefined}
          className="my-4 flex items-center gap-2 rounded-lg border border-destructive/30 bg-destructive/5 px-3 py-2 text-ui"
        >
          <AlertTriangleIcon className="size-4 shrink-0 text-destructive" />
          <span className="flex-1">
            Couldn&apos;t load your tasks. Check your connection and try again.
          </span>
          <Button
            variant="outline"
            size="sm"
            className={PHONE_TAP_HEIGHT}
            componentId="global-tasks.retry"
            onClick={() => {
              setRetrying(true);
              void tasks.refetch().finally(() => setRetrying(false));
            }}
          >
            Retry
          </Button>
        </div>
      )}
      {(tasks.isPending || retrying) && (
        <p className="py-6 text-sm text-muted-foreground">Loading tasks…</p>
      )}
      {tasks.isSuccess && filtered.length === 0 && (
        <p className="py-6 text-sm text-muted-foreground" data-testid="global-tasks-empty">
          No tasks here yet. Use New task to hand one off.
        </p>
      )}
      {tasks.data?.truncated && (
        <p className="pb-2 text-xs text-muted-foreground" data-testid="global-tasks-truncated">
          Showing the most recently updated tasks only. Filter by project to see older ones on a
          board.
        </p>
      )}

      <div className="flex flex-col gap-3" data-testid="global-tasks-list">
        {groups.needsYou.length > 0 && (
          <TaskGroup
            id="needs-you"
            tone="needs"
            icon={<CircleAlertIcon className="size-4 text-pink-600" />}
            title="Needs you"
            tasks={groups.needsYou}
            lit={lit}
            onOpen={open}
          />
        )}
        {groups.active.map((group) => (
          <TaskGroup
            key={group.key}
            id={`group-${group.key}`}
            tone="active"
            icon={
              grouping === "project" ? (
                <FolderIcon className="size-4 text-muted-foreground" />
              ) : group.key === NOT_STARTED_GROUP ? (
                <CircleIcon className="size-4 text-muted-foreground" />
              ) : (
                <CircleDotIcon className="size-4 text-amber-500" />
              )
            }
            title={group.title}
            tasks={group.tasks}
            lit={lit}
            onOpen={open}
          />
        ))}
        {groups.done.length > 0 && (
          <section data-testid="global-tasks-done">
            <button
              type="button"
              className="flex items-center gap-2 px-3 py-2 text-sm text-muted-foreground hover:text-foreground"
              aria-expanded={doneOpen}
              onClick={() => setDoneOpen((value) => !value)}
            >
              <CircleCheckIcon className="size-4 text-violet-600" />
              {doneHeading(doneDays)}
              <span>{groups.done.length}</span>
              {doneOpen ? (
                <ChevronDownIcon className="size-3.5" />
              ) : (
                <ChevronRightIcon className="size-3.5" />
              )}
            </button>
            {doneOpen &&
              groups.done.map((task) => <TaskRow key={task.id} task={task} onOpen={open} />)}
          </section>
        )}
      </div>
      {newOpen && (
        <NewTaskDialog
          open={newOpen}
          onOpenChange={setNewOpen}
          projects={tasks.data?.projects ?? []}
          agents={tasks.data?.agents ?? []}
          onCreated={created}
        />
      )}
    </PageScroll>
  );
}

/** Put the just-filed task first in whichever group holds it, so it isn't below the fold. */
function leadWith(groups: TaskGroups, id: string | undefined): TaskGroups {
  if (!id) return groups;
  const lead = (tasks: GlobalTask[]) => {
    const index = tasks.findIndex((task) => task.id === id);
    return index <= 0 ? tasks : [tasks[index], ...tasks.slice(0, index), ...tasks.slice(index + 1)];
  };
  return {
    needsYou: lead(groups.needsYou),
    active: groups.active.map((group) => ({ ...group, tasks: lead(group.tasks) })),
    done: groups.done,
  };
}

function TaskGroup({
  id,
  tone,
  icon,
  title,
  tasks,
  lit,
  onOpen,
}: {
  id: string;
  tone: "needs" | "active";
  icon: ReactNode;
  title: string;
  tasks: GlobalTask[];
  /** The row to light up, as a just-filed task. */
  lit?: string | null;
  onOpen: (task: GlobalTask) => void;
}) {
  return (
    <section data-testid={`global-tasks-${id}`}>
      <h2
        className={cn(
          "flex items-center gap-2 rounded-md px-3 py-1.5 text-sm font-semibold",
          tone === "needs"
            ? "bg-pink-50 text-pink-700 dark:bg-pink-950/40 dark:text-pink-300"
            : "bg-muted",
        )}
      >
        {icon}
        {title}
        <span className="font-normal text-muted-foreground">{tasks.length}</span>
      </h2>
      {tasks.map((task) => (
        <TaskRow key={task.id} task={task} lit={task.id === lit} onOpen={onOpen} />
      ))}
    </section>
  );
}

function StateIcon({ task }: { task: GlobalTask }) {
  if (task.needs_you)
    return <CircleAlertIcon className="size-4 text-pink-600" aria-label="Needs you" />;
  if (task.state === "done") {
    return task.canceled ? (
      <CircleXIcon className="size-4 text-muted-foreground" aria-label="Canceled" />
    ) : (
      <CircleCheckIcon className="size-4 text-violet-600" aria-label="Done" />
    );
  }
  if (task.started === false)
    return <CircleIcon className="size-4 text-muted-foreground" aria-label="Not started" />;
  return <CircleDotIcon className="size-4 text-amber-500" aria-label="In progress" />;
}

function TaskRow({
  task,
  lit = false,
  onOpen,
}: {
  task: GlobalTask;
  lit?: boolean;
  onOpen: (task: GlobalTask) => void;
}) {
  const subtitle = task.needs_you
    ? (task.ask?.question ?? approvalWait(task) ?? "Waiting on you")
    : task.latest_update && currentBriefWording(task.latest_update);
  const overdue = isOverdue(task);
  // The row's icon carries its state, whatever the grouping, so only Canceled (which
  // shares Done's section) is spelled out; Stuck and Paused have their own flags.
  const state = listedTaskState(task);
  const showState = state === "Canceled";
  const target = formatTarget(task.target_date);
  // A task without a target date shows when it last moved.
  const date = target ?? formatUpdated(task.updated_at);
  const owner = task.agent_id ? task.agent : task.project_name;
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid={`global-task-${task.id}`}
      data-lit={lit || undefined}
      className={cn(
        "flex cursor-pointer flex-wrap items-start gap-x-3 gap-y-2 border-b border-border px-3 py-2.5 transition-colors duration-700 hover:bg-muted/50 md:items-center",
        lit && "bg-amber-100/70 dark:bg-amber-900/30",
      )}
      onClick={() => onOpen(task)}
      onKeyDown={(event) => {
        if (event.key === "Enter") onOpen(task);
      }}
    >
      <span className="flex h-5 shrink-0 items-center md:h-auto">
        <StateIcon task={task} />
      </span>
      {/* Beside answer buttons the text keeps a readable width; past it they wrap below. */}
      <div className={cn("flex-1", task.needs_you ? "min-w-56" : "min-w-0")}>
        <div className="flex items-start gap-2 md:items-center">
          <span
            className={cn(TASK_LIST_TITLE_CLASS, "text-sm")}
            data-testid={`task-row-title-${task.id}`}
          >
            {task.title}
          </span>
          <UrgentMark priority={task.priority} />
          {showState && (
            <span
              className="shrink-0 whitespace-nowrap text-xs text-muted-foreground"
              data-testid={`task-row-state-${task.id}`}
            >
              {state}
            </span>
          )}
        </div>
        {subtitle && (
          <div
            className={cn(
              "line-clamp-2 text-xs break-words md:line-clamp-none md:truncate",
              task.needs_you ? "text-pink-700 dark:text-pink-300" : "text-muted-foreground",
            )}
          >
            {subtitle}
          </div>
        )}
        <div
          className="mt-0.5 flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground md:hidden"
          data-testid={`task-row-meta-${task.id}`}
        >
          {task.agent_id && <AgentMark builtin={task.agent_builtin} />}
          {owner && <span className="truncate">{owner}</span>}
          {owner && date && <span aria-hidden="true">·</span>}
          {date && (
            <span
              className={cn(
                "shrink-0 whitespace-nowrap",
                target && overdue && "font-medium text-red-700 dark:text-red-300",
              )}
            >
              {date}
            </span>
          )}
        </div>
      </div>
      {task.needs_you && <AnswerInPlace task={task} inline />}
      {task.paused === "budget" && (
        <span
          className="shrink-0 whitespace-nowrap rounded bg-sky-50 px-1.5 py-0.5 text-xs font-semibold text-sky-800 dark:bg-sky-950/40 dark:text-sky-300"
          data-testid={`task-row-paused-${task.id}`}
        >
          {PAUSED_BUDGET_LABEL}
        </span>
      )}
      {handOffStatus(task) && (
        <span
          className="shrink-0 whitespace-nowrap rounded bg-muted px-1.5 py-0.5 text-xs font-semibold text-muted-foreground"
          data-testid={`task-row-hand-off-${task.id}`}
        >
          {handOffStatus(task)}
        </span>
      )}
      {task.stuck && (
        <span
          className="shrink-0 rounded bg-red-50 px-1.5 py-0.5 text-xs font-semibold text-red-700 dark:bg-red-950/40 dark:text-red-300"
          title={task.stuck_reason ?? undefined}
          data-testid={`task-row-stuck-${task.id}`}
        >
          {task.stuck_reason ? `Stuck: ${task.stuck_reason}` : "Stuck"}
        </span>
      )}
      {overdue && (
        <span className="shrink-0 rounded bg-red-50 px-1.5 py-0.5 text-xs font-semibold text-red-700 dark:bg-red-950/40 dark:text-red-300">
          Overdue
        </span>
      )}
      {/* One unit, so when it wraps below a question's answers it stays at the right,
          under the other rows' columns. A phone shows them in the meta line instead. */}
      <div
        className="ml-auto hidden shrink-0 items-center gap-3 md:flex"
        data-testid={`task-row-columns-${task.id}`}
      >
        {/* No project, no column: the title takes its width. The agent and date columns are
            fixed and end the row, so they still line up with the other rows'. */}
        {hasProject(task) && (
          <span
            className="flex w-40 items-center gap-1.5 text-xs text-muted-foreground"
            data-testid={`task-row-project-${task.id}`}
          >
            <FolderIcon className="size-3.5 shrink-0" />
            <span className="truncate" title={task.project_name}>
              {task.project_name}
            </span>
          </span>
        )}
        <span
          className="flex w-52 items-center gap-1.5 text-xs"
          data-testid={`task-row-agent-${task.id}`}
        >
          {task.agent_id && <AgentMark builtin={task.agent_builtin} />}
          <span
            className="truncate"
            title={task.agent && task.agent.length > AGENT_COLUMN_CHARS ? task.agent : undefined}
          >
            {task.agent ?? ""}
          </span>
        </span>
        <span
          className={cn(
            "w-14 text-right text-xs",
            overdue ? "font-medium text-red-700 dark:text-red-300" : "text-muted-foreground",
          )}
          data-testid={`task-row-date-${task.id}`}
        >
          {date ?? ""}
        </span>
      </div>
    </div>
  );
}
