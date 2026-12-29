import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronDownIcon,
  ChevronRightIcon,
  CircleAlertIcon,
  CircleCheckIcon,
  CircleDotIcon,
  CircleXIcon,
  FilterIcon,
  FolderIcon,
  PlusIcon,
  SlidersHorizontalIcon,
  XIcon,
} from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";

import { PageScroll } from "@/components/PageScroll";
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
  approveTask,
  type GlobalTask,
  globalTaskKeys,
  holdTask,
  listGlobalTasks,
  replyToTask,
  type TaskShow,
} from "@/lib/globalTasksApi";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { NewTaskDialog } from "@/pages/globalTasks/NewTaskDialog";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  type FilterKey,
  filterOptions,
  type GroupBy,
  groupTasks,
  NO_PROJECT,
  type TaskFilters,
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

function doneHeading(days: number): string {
  if (days === 1) return "Done today";
  if (days === 7) return "Done this week";
  return `Done in the past ${days} days`;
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

  const tasks = useQuery({
    queryKey: globalTaskKeys.list(show, doneDays),
    queryFn: ({ signal }) => listGlobalTasks(show, doneDays, signal),
    refetchInterval: 30_000,
  });
  const rows = useMemo(() => tasks.data?.data ?? [], [tasks.data]);
  const options = useMemo(() => filterOptions(rows), [rows]);
  const filtered = useMemo(() => applyTaskFilters(rows, filters), [rows, filters]);
  const groups = useMemo(() => groupTasks(filtered, groupBy), [filtered, groupBy]);

  const toggle = (key: FilterKey, value: string) =>
    setFilters((current) => {
      const values = current[key];
      return {
        ...current,
        [key]: values.includes(value) ? values.filter((v) => v !== value) : [...values, value],
      };
    });

  const open = (task: GlobalTask) => {
    if (task.number != null) navigate(`/projects/${task.project_id}/T-${task.number}`);
  };

  return (
    <PageScroll maxWidthClassName="max-w-5xl" contentClassName="px-4 md:px-8">
      <div className="mb-6 flex items-start justify-between gap-4">
        <h1 className="text-2xl font-medium">Tasks</h1>
        <Button
          className="shrink-0"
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
              componentId="global-tasks.show"
              data-testid="global-tasks-show"
            >
              <span className="text-muted-foreground">Show</span>
              {show === "mine" ? "Mine" : "Everything I can see"}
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
              className="inline-flex h-7 items-center gap-1.5 rounded-md border border-border px-2 text-sm"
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
                className="text-muted-foreground hover:text-foreground"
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
              className="border border-dashed border-border text-muted-foreground"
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
                value={groupBy}
                onValueChange={(value) => setGroupBy(value as GroupBy)}
              >
                <DropdownMenuRadioItem value="state">State</DropdownMenuRadioItem>
                <DropdownMenuRadioItem value="project">Project</DropdownMenuRadioItem>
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

      {tasks.isError && (
        <p role="alert" className="py-6 text-sm text-destructive">
          Couldn&apos;t load tasks. {tasks.error instanceof Error ? tasks.error.message : ""}
        </p>
      )}
      {tasks.isPending && <p className="py-6 text-sm text-muted-foreground">Loading tasks…</p>}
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
            onOpen={open}
          />
        )}
        {groups.active.map((group) => (
          <TaskGroup
            key={group.key}
            id={`group-${group.key}`}
            tone="active"
            icon={
              groupBy === "project" ? (
                <FolderIcon className="size-4 text-muted-foreground" />
              ) : (
                <CircleDotIcon className="size-4 text-amber-500" />
              )
            }
            title={group.title}
            tasks={group.tasks}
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
        />
      )}
    </PageScroll>
  );
}

function TaskGroup({
  id,
  tone,
  icon,
  title,
  tasks,
  onOpen,
}: {
  id: string;
  tone: "needs" | "active";
  icon: ReactNode;
  title: string;
  tasks: GlobalTask[];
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
        <TaskRow key={task.id} task={task} onOpen={onOpen} />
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
  return <CircleDotIcon className="size-4 text-amber-500" aria-label="In progress" />;
}

function TaskRow({ task, onOpen }: { task: GlobalTask; onOpen: (task: GlobalTask) => void }) {
  const subtitle = task.needs_you ? (task.ask?.question ?? "Waiting on you") : task.latest_update;
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid={`global-task-${task.id}`}
      className="flex cursor-pointer items-center gap-3 border-b border-border px-3 py-2.5 hover:bg-muted/50"
      onClick={() => onOpen(task)}
      onKeyDown={(event) => {
        if (event.key === "Enter") onOpen(task);
      }}
    >
      <StateIcon task={task} />
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="truncate text-sm">{task.title}</span>
          {task.state === "done" && task.canceled && (
            <span className="text-xs text-muted-foreground">Canceled</span>
          )}
          {task.state === "in_progress" && !task.needs_you && (
            <span className="text-xs text-muted-foreground">{task.stage.name}</span>
          )}
        </div>
        {subtitle && (
          <div
            className={cn(
              "truncate text-xs",
              task.needs_you ? "text-pink-700 dark:text-pink-300" : "text-muted-foreground",
            )}
          >
            {subtitle}
          </div>
        )}
        {task.needs_you && <AnswerInPlace task={task} />}
      </div>
      {task.stuck && (
        <span className="rounded bg-red-50 px-1.5 py-0.5 text-xs font-semibold text-red-700 dark:bg-red-950/40 dark:text-red-300">
          Stuck
        </span>
      )}
      <span className="hidden w-56 items-center gap-1.5 truncate text-xs text-muted-foreground md:flex">
        <FolderIcon className="size-3.5 shrink-0" />
        <span className="truncate">{task.project_name}</span>
      </span>
      <span className="hidden w-32 truncate text-xs md:block">{task.agent ?? ""}</span>
      <span className="w-14 text-right text-xs text-muted-foreground">
        {formatTarget(task.target_date) ?? ""}
      </span>
    </div>
  );
}

/** Approve, Hold or Reply, written to the task's ticket without leaving the list. */
function AnswerInPlace({ task }: { task: GlobalTask }) {
  const queryClient = useQueryClient();
  const [replying, setReplying] = useState(false);
  const [text, setText] = useState("");
  const answer = useMutation({
    mutationFn: (action: () => Promise<unknown>) => action(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
  });
  const isQuestion = task.ask?.reason === "question" && (task.ask.options ?? []).length === 0;
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();

  return (
    // The row opens the task; clicks on its answers stay here.
    <div className="mt-1.5 flex flex-wrap items-center gap-2" onClick={stop} onKeyDown={stop}>
      {!isQuestion && (
        <>
          <Button
            size="xs"
            className="bg-pink-600 text-white hover:bg-pink-700"
            componentId="global-tasks.approve"
            disabled={answer.isPending}
            onClick={() => answer.mutate(() => approveTask(task))}
          >
            Approve
          </Button>
          <Button
            size="xs"
            variant="outline"
            componentId="global-tasks.hold"
            disabled={answer.isPending}
            onClick={() => answer.mutate(() => holdTask(task))}
          >
            Hold
          </Button>
        </>
      )}
      {!replying ? (
        <Button
          size="xs"
          variant="outline"
          componentId="global-tasks.reply"
          disabled={answer.isPending}
          onClick={() => setReplying(true)}
        >
          Reply
        </Button>
      ) : (
        <form
          className="flex flex-1 items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (!text.trim()) return;
            answer.mutate(() => replyToTask(task, text.trim()));
          }}
        >
          <input
            autoFocus
            value={text}
            aria-label={`Reply to ${task.title}`}
            className="h-7 min-w-0 flex-1 rounded-md border border-input bg-background px-2 text-sm"
            onChange={(event) => setText(event.target.value)}
          />
          <Button
            size="xs"
            type="submit"
            componentId="global-tasks.reply.send"
            disabled={answer.isPending || !text.trim()}
          >
            Send
          </Button>
        </form>
      )}
      {answer.error && (
        <span role="alert" className="text-xs text-destructive">
          {answer.error instanceof Error ? answer.error.message : "Couldn't answer"}
        </span>
      )}
    </div>
  );
}
