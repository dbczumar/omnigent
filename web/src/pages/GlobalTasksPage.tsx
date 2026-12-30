import {
  AlertTriangleIcon,
  ChevronDownIcon,
  ChevronLeftIcon,
  ChevronRightIcon,
  FilterIcon,
  FolderIcon,
  PlusIcon,
  SearchIcon,
  SlidersHorizontalIcon,
  XIcon,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { PageScroll } from "@/components/PageScroll";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { useDocumentTitle } from "@/lib/documentTitle";
import type { GlobalTask, TaskShow } from "@/lib/globalTasksApi";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import { useViewerId } from "@/hooks/useViewerId";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { type CreatedTask, NewTaskDialog } from "@/pages/globalTasks/NewTaskDialog";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { TaskList, useTaskList } from "@/pages/globalTasks/TaskList";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  type FilterKey,
  filterOptions,
  type GroupBy,
  groupTasks,
  hasProject,
  NO_PROJECT,
  type TaskFilters,
  type TaskGroups,
} from "@/pages/globalTasks/taskGrouping";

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

/** Phone controls are full 44px tap targets; desktop keeps its compact toolbar. */
const PHONE_TAP_HEIGHT = "max-md:h-11";

/** The global Tasks list: every task you can see, one list with filters, Needs you on top. */
export function GlobalTasksPage() {
  useDocumentTitle("Tasks");
  const navigate = useNavigate();
  const isMobile = useIsMobileViewport();
  const [show, setShow] = useState<TaskShow>("mine");
  const [doneDays, setDoneDays] = useState(7);
  const [doneOpen, setDoneOpen] = useState(false);
  const [groupBy, setGroupBy] = useState<GroupBy>("state");
  const [filters, setFilters] = useState<TaskFilters>(EMPTY_TASK_FILTERS);
  const [search, setSearch] = useState("");
  const [newOpen, setNewOpen] = useState(false);
  // On a phone, the Filter menu shows one filter's choices in its place, as the ⋯ menu's Move does.
  const [filterPage, setFilterPage] = useState<FilterKey | null>(null);
  // Choices toggled while the Filter menu is open stay listed until it closes, so a mis-tap
  // can be undone in place.
  const [toggledChoices, setToggledChoices] = useState<ReadonlySet<string>>(new Set());
  // A picked value's name, for when no task in the list carries it any more.
  const pickedLabels = useRef(new Map<string, string>());
  // The task just filed here: it leads its group, and is scrolled to and lit up once listed.
  const [fresh, setFresh] = useState<CreatedTask | null>(null);
  const [lit, setLit] = useState<string | null>(null);
  // Only a Retry the person asked for swaps the error for loading; a background poll doesn't.
  const [retrying, setRetrying] = useState(false);

  const viewerId = useViewerId();
  const tasks = useTaskList({ show, doneDays });
  const rows = useMemo(() => tasks.data?.data ?? [], [tasks.data]);
  const options = useMemo(() => filterOptions(rows, { doneOpen }), [rows, doneOpen]);
  const filtered = useMemo(() => {
    const query = search.trim().toLowerCase();
    const matching = applyTaskFilters(rows, filters);
    return query ? matching.filter((task) => task.title.toLowerCase().includes(query)) : matching;
  }, [rows, filters, search]);
  // Agent tasks belong to agents, not projects, so a list of only those has nothing to
  // group by project.
  const hasProjects = useMemo(() => rows.some(hasProject), [rows]);
  const grouping: GroupBy = groupBy === "project" && !hasProjects ? "state" : groupBy;
  const groups = useMemo(
    () => leadWith(groupTasks(filtered, grouping, tasks.data?.recovery_asks), fresh?.ticket.id),
    [filtered, grouping, fresh, tasks.data?.recovery_asks],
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

  const choiceLabel = (key: FilterKey, value: string) =>
    options[key].find((option) => option.value === value)?.label ??
    pickedLabels.current.get(`${key}:${value}`) ??
    value;

  // A value with no tasks in this view would only empty the list, so it's offered once picked.
  const filterChoices = (key: FilterKey) => {
    const listed = new Set(options[key].map((option) => option.value));
    const choices = [
      ...options[key].filter(
        (option) =>
          option.count > 0 ||
          filters[key].includes(option.value) ||
          toggledChoices.has(`${key}:${option.value}`),
      ),
      ...filters[key]
        .filter((value) => !listed.has(value))
        .map((value) => ({ value, label: choiceLabel(key, value), count: 0 })),
    ];
    return (
      <>
        <DropdownMenuLabel>{FILTER_NAMES[key]}</DropdownMenuLabel>
        {choices.length === 0 && (
          <div className="px-2 py-1.5 text-sm text-muted-foreground">Nothing yet</div>
        )}
        {choices.map((option) => (
          <DropdownMenuCheckboxItem
            key={option.value}
            checked={filters[key].includes(option.value)}
            onSelect={(event) => event.preventDefault()}
            onCheckedChange={() => {
              pickedLabels.current.set(`${key}:${option.value}`, option.label);
              setToggledChoices((current) => new Set(current).add(`${key}:${option.value}`));
              toggle(key, option.value);
            }}
            className="mobile-touch-target items-start"
          >
            {key === "project" && option.value !== NO_PROJECT && (
              <FolderIcon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
            )}
            {/* A long name takes two lines at most, so its count stays in the column. */}
            <span className="line-clamp-2 min-w-0 flex-1 wrap-anywhere whitespace-normal">
              {option.label}
            </span>
            <span
              className="shrink-0 pl-4 text-right text-xs text-muted-foreground tabular-nums"
              data-testid={`global-tasks-filter-count-${key}-${option.value}`}
            >
              {option.count}
            </span>
          </DropdownMenuCheckboxItem>
        ))}
      </>
    );
  };

  return (
    <PageScroll
      maxWidthClassName="max-w-4xl"
      className="[scrollbar-gutter:stable]"
      contentClassName="px-4 md:px-8"
    >
      {/* The subtitle runs full width under the title row, so a phone keeps it short. */}
      <div className="mb-6 flex flex-col gap-1">
        <div className="flex items-center justify-between gap-4">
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
        <p className="text-ui text-muted-foreground">
          Work you've handed to agents, and what they need from you.
        </p>
      </div>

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

      <div className="mb-6 flex flex-wrap items-center gap-2">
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
              <DropdownMenuRadioItem value="mine" className="mobile-touch-target">
                Mine
              </DropdownMenuRadioItem>
              <DropdownMenuRadioItem value="all" className="mobile-touch-target">
                Everything I can see
              </DropdownMenuRadioItem>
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
              {filters[key].map((value) => choiceLabel(key, value)).join(", ")}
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

        <DropdownMenu
          onOpenChange={(menuOpen) => {
            if (menuOpen) return;
            setFilterPage(null);
            setToggledChoices(new Set());
          }}
        >
          <DropdownMenuTrigger asChild>
            <Button
              variant="outline"
              size="sm"
              componentId="global-tasks.filter"
              data-testid="global-tasks-filter"
              className={PHONE_TAP_HEIGHT}
            >
              <FilterIcon className="size-3.5" />
              Filter
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className={cn(isMobile && "max-w-[calc(100vw-2rem)]")}>
            {isMobile && filterPage !== null ? (
              <>
                <DropdownMenuItem
                  data-testid="global-tasks-filter-back"
                  className="mobile-touch-target"
                  onSelect={(event) => {
                    event.preventDefault();
                    setFilterPage(null);
                  }}
                >
                  <ChevronLeftIcon className="size-3.5" />
                  Back
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                {filterChoices(filterPage)}
              </>
            ) : isMobile ? (
              (Object.keys(FILTER_NAMES) as FilterKey[]).map((key) => (
                <DropdownMenuItem
                  key={key}
                  data-testid={`global-tasks-filter-${key}`}
                  className="mobile-touch-target"
                  onSelect={(event) => {
                    event.preventDefault();
                    setFilterPage(key);
                  }}
                >
                  <span className="flex-1">{FILTER_NAMES[key]}</span>
                  <ChevronRightIcon className="size-3.5 text-muted-foreground" />
                </DropdownMenuItem>
              ))
            ) : (
              (Object.keys(FILTER_NAMES) as FilterKey[]).map((key) => (
                <DropdownMenuSub key={key}>
                  <DropdownMenuSubTrigger data-testid={`global-tasks-filter-${key}`}>
                    {FILTER_NAMES[key]}
                  </DropdownMenuSubTrigger>
                  <DropdownMenuSubContent className="max-w-(--radix-dropdown-menu-content-available-width)">
                    {filterChoices(key)}
                  </DropdownMenuSubContent>
                </DropdownMenuSub>
              ))
            )}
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
                <DropdownMenuRadioItem value="state" className="mobile-touch-target">
                  State
                </DropdownMenuRadioItem>
                {hasProjects && (
                  <DropdownMenuRadioItem value="project" className="mobile-touch-target">
                    Project
                  </DropdownMenuRadioItem>
                )}
                <DropdownMenuRadioItem value="agent" className="mobile-touch-target">
                  Agent
                </DropdownMenuRadioItem>
              </DropdownMenuRadioGroup>
              <DropdownMenuSeparator />
              <DropdownMenuLabel>Show done tasks from</DropdownMenuLabel>
              <DropdownMenuRadioGroup
                value={String(doneDays)}
                onValueChange={(value) => setDoneDays(Number(value))}
              >
                {DONE_WINDOWS.map((window) => (
                  <DropdownMenuRadioItem
                    key={window.days}
                    value={String(window.days)}
                    className="mobile-touch-target"
                  >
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
          {search.trim() && rows.length > 0
            ? "No tasks match your search."
            : "No tasks here yet. Use New task to hand one off."}
        </p>
      )}
      {tasks.data?.truncated && (
        <p className="pb-2 text-xs text-muted-foreground" data-testid="global-tasks-truncated">
          Showing the most recently updated tasks only. Filter by project to see older ones on a
          board.
        </p>
      )}

      <TaskList
        groups={groups}
        grouping={grouping}
        doneDays={doneDays}
        doneFold={{ open: doneOpen, onOpenChange: setDoneOpen }}
        lit={lit}
        onOpen={open}
        context={{ viewerId }}
      />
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
    recoveries: groups.recoveries,
    needsYou: lead(groups.needsYou),
    active: groups.active.map((group) => ({ ...group, tasks: lead(group.tasks) })),
    done: groups.done,
  };
}
