import { useQuery } from "@tanstack/react-query";
import {
  ChevronDownIcon,
  ChevronRightIcon,
  CircleAlertIcon,
  CircleCheckIcon,
  CircleDotIcon,
  CircleIcon,
  CircleXIcon,
  FolderIcon,
} from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";

import { RunningDot } from "@/components/RunningDot";
import { UrgentMark } from "@/components/TicketPriority";
import { useWorkingTasks } from "@/hooks/useOmniAgentsWorking";
import {
  approvalWait,
  type GlobalTask,
  globalTaskKeys,
  handOffStatus,
  listTasks,
  PAUSED_BUDGET_LABEL,
  type TaskListScope,
  waitingMilestoneTask,
} from "@/lib/globalTasksApi";
import { useNavigate } from "@/lib/routing";
import { cn } from "@/lib/utils";
import { AgentMark } from "@/pages/globalTasks/AgentMark";
import { AnswerInPlace } from "@/pages/globalTasks/AnswerInPlace";
import {
  type GroupBy,
  hasProject,
  isOverdue,
  NOT_STARTED_GROUP,
  STUCK_GROUP,
  type TaskGroups,
} from "@/pages/globalTasks/taskGrouping";
import {
  briefForViewer,
  questionForViewer,
  splitAskContext,
} from "@/projectHome/factoryTicketLabels";
import { projectHomePath } from "@/projectHome/projectHomeNavigation";
import { currentBriefWording } from "@/shell/agentTasks/taskBriefWording";
import { listedTaskState } from "@/shell/agentTasks/taskState";

/** Refetch often enough that a new question shows up while the list is open. */
const TASK_LIST_REFETCH_MS = 30_000;

/** The one query behind every task list: the Tasks page, an agent's Tasks tab, a project page. */
export function useTaskList(scope: TaskListScope | null) {
  return useQuery({
    queryKey: globalTaskKeys.scope(scope ?? { doneDays: 0, project: "" }),
    queryFn: ({ signal }) => listTasks(scope as TaskListScope, signal),
    enabled: scope != null,
    refetchInterval: TASK_LIST_REFETCH_MS,
  });
}

export function doneHeading(days: number): string {
  if (days === 1) return "Done today";
  if (days === 7) return "Done this week";
  return `Done in the past ${days} days`;
}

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

/** Per-row additions a host passes in, so every list renders the same row. */
export interface TaskRowContext {
  viewerId?: string | null;
  /** Who asked for the task, when the list mixes requesters. */
  requesterOf?: (task: GlobalTask) => string | null;
  /** Extra text at the end of the row's details, such as an agent's task cost. */
  extraOf?: (task: GlobalTask) => ReactNode;
  /** Whether a worker on the task has a turn running; the list reads it for its rows. */
  workingOf?: (task: GlobalTask) => boolean;
}

const NO_ROW_CONTEXT: TaskRowContext = {};

/**
 * Grouped tasks, as every task list shows them: Needs you on top, then the active groups,
 * then Done folded away. The rows lay out by the list's own width, not the screen's, so a
 * side panel gets the same compact rows a phone does.
 */
export function TaskList({
  groups,
  grouping,
  doneDays,
  lit = null,
  needsYouLead = null,
  onOpen,
  context: hostContext = NO_ROW_CONTEXT,
  doneFold,
}: {
  groups: TaskGroups;
  grouping: GroupBy;
  doneDays: number;
  /** Other things waiting on the viewer, such as tool approvals, shown first under Needs you. */
  needsYouLead?: { count: number; content: ReactNode } | null;
  /** The row to light up, as a just-filed task. */
  lit?: string | null;
  onOpen: (task: GlobalTask) => void;
  context?: TaskRowContext;
  /** Whether Done is unfolded, for a host that needs to know; the list keeps it otherwise. */
  doneFold?: { open: boolean; onOpenChange: (open: boolean) => void };
}) {
  const taskWorking = useWorkingTasks();
  const context = useMemo(
    () => ({
      ...hostContext,
      workingOf: (task: GlobalTask) => taskWorking(task.project_id, task.id),
    }),
    [hostContext, taskWorking],
  );
  const [ownDoneOpen, setOwnDoneOpen] = useState(false);
  const { open: doneOpen, onOpenChange: setDoneOpen } = doneFold ?? {
    open: ownDoneOpen,
    onOpenChange: setOwnDoneOpen,
  };
  // Canceled tasks fold in with Done but weren't done, so the count leaves them out.
  const doneCount = groups.done.filter((task) => !task.canceled).length;
  return (
    <div className="@container flex flex-col gap-3" data-testid="global-tasks-list">
      {(groups.needsYou.length > 0 || needsYouLead != null) && (
        <TaskGroup
          id="needs-you"
          tone="needs"
          icon={<CircleAlertIcon className="size-4 text-pink-600" />}
          title="Needs you"
          tasks={groups.needsYou}
          lead={needsYouLead}
          lit={lit}
          onOpen={onOpen}
          context={context}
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
            ) : group.key === STUCK_GROUP ? (
              <CircleAlertIcon className="size-4 text-red-600" />
            ) : group.key === NOT_STARTED_GROUP ? (
              <CircleIcon className="size-4 text-muted-foreground" />
            ) : (
              <CircleDotIcon className="size-4 text-amber-500" />
            )
          }
          title={group.title}
          tasks={group.tasks}
          lit={lit}
          onOpen={onOpen}
          context={context}
        />
      ))}
      {groups.done.length > 0 && (
        <section data-testid="global-tasks-done">
          <button
            type="button"
            className="flex items-center gap-2 px-3 py-2 text-sm text-muted-foreground hover:text-foreground"
            aria-expanded={doneOpen}
            aria-label={`${doneHeading(doneDays)}, ${doneCount}`}
            onClick={() => setDoneOpen(!doneOpen)}
          >
            <CircleCheckIcon className="size-4 text-violet-600" />
            {doneHeading(doneDays)}
            <span>{doneCount}</span>
            {doneOpen ? (
              <ChevronDownIcon className="size-3.5" />
            ) : (
              <ChevronRightIcon className="size-3.5" />
            )}
          </button>
          {doneOpen &&
            groups.done.map((task) => (
              <TaskRow key={task.id} task={task} onOpen={onOpen} context={context} />
            ))}
        </section>
      )}
    </div>
  );
}

function TaskGroup({
  id,
  tone,
  icon,
  title,
  tasks,
  lead = null,
  lit,
  onOpen,
  context,
}: {
  id: string;
  tone: "needs" | "active";
  icon: ReactNode;
  title: string;
  tasks: GlobalTask[];
  lead?: { count: number; content: ReactNode } | null;
  lit: string | null;
  onOpen: (task: GlobalTask) => void;
  context: TaskRowContext;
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
        <span className="font-normal text-muted-foreground">
          {tasks.length + (lead?.count ?? 0)}
        </span>
      </h2>
      {lead?.content}
      {tasks.map((task) => (
        <TaskRow
          key={task.id}
          task={task}
          lit={task.id === lit}
          onOpen={onOpen}
          context={context}
        />
      ))}
    </section>
  );
}

function StateIcon({ task, working }: { task: GlobalTask; working: boolean }) {
  if (task.needs_you)
    return <CircleAlertIcon className="size-4 text-pink-600" aria-label="Needs you" />;
  if (task.state === "done") {
    return task.canceled ? (
      <CircleXIcon className="size-4 text-muted-foreground" aria-label="Canceled" />
    ) : (
      <CircleCheckIcon className="size-4 text-violet-600" aria-label="Done" />
    );
  }
  // Checked after Done: a done task's leftover turn isn't work anyone waits on.
  if (working) {
    return (
      <span role="img" aria-label="Working" data-testid={`task-row-working-${task.id}`}>
        <RunningDot className="size-4" />
      </span>
    );
  }
  if (task.stuck) return <CircleAlertIcon className="size-4 text-red-600" aria-label="Stuck" />;
  if (task.started === false)
    return <CircleIcon className="size-4 text-muted-foreground" aria-label="Not started" />;
  return <CircleDotIcon className="size-4 text-amber-500" aria-label="In progress" />;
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
      data-testid={`task-row-task-project-${task.id}`}
      aria-label={`Open project ${project.name}`}
      className="shrink-0 font-medium text-brand-accent hover:underline"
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

const FLAG_CLASS = "shrink-0 whitespace-nowrap rounded px-1.5 py-0.5 text-xs font-semibold";
const RED_FLAG_CLASS = "bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300";

export function TaskRow({
  task,
  lit = false,
  onOpen,
  context = NO_ROW_CONTEXT,
}: {
  task: GlobalTask;
  lit?: boolean;
  onOpen: (task: GlobalTask) => void;
  context?: TaskRowContext;
}) {
  const { viewerId = null, requesterOf, extraOf, workingOf } = context;
  // A question on one of the task's milestones is answered on that milestone.
  const milestone = task.ask == null ? (task.waiting_on ?? null) : null;
  const asked = milestone ? waitingMilestoneTask(task) : task;
  // An ask's "Waiting: … Meanwhile: …" is context: muted under the question it follows.
  const asking = task.needs_you
    ? splitAskContext(
        questionForViewer(
          asked.ask?.question ?? approvalWait(asked) ?? asked.needs_human ?? "Waiting on you",
          viewerId,
        ),
      )
    : null;
  const askContext = asking?.context ?? null;
  const subtitle = asking
    ? asking.question
    : task.latest_update &&
      briefForViewer(currentBriefWording(task.latest_update), viewerId, {
        address: task.ask != null,
      });
  const overdue = isOverdue(task);
  // A reason runs long; Paused and Overdue are short.
  const flagsBelow = task.stuck;
  // The row's icon carries its state, whatever the grouping, so only Canceled (which
  // shares Done's section) is spelled out; Stuck and Paused have their own flags.
  const state = listedTaskState(task);
  const showState = state === "Canceled";
  const target = formatTarget(task.target_date);
  // A task without a target date shows when it last moved.
  const date = target ?? formatUpdated(task.updated_at);
  const owner = task.agent_id ? task.agent : task.project_name;
  const requester = requesterOf?.(task) ?? null;
  const extra = extraOf?.(task) ?? null;
  const details = [
    milestone ? `on “${milestone.title}”` : null,
    task.progress ? `${task.progress.done}/${task.progress.total} done` : null,
    task.via ? `via ${task.via}` : null,
    requester ? `requested by ${requester}` : null,
  ].filter(Boolean);
  const handOff = handOffStatus(task);
  const hasDetails =
    details.length > 0 || handOff != null || task.task_project != null || extra != null;
  return (
    <div
      role="button"
      tabIndex={0}
      data-testid={`global-task-${task.id}`}
      data-lit={lit || undefined}
      className={cn(
        "flex cursor-pointer flex-wrap items-start gap-x-3 gap-y-2 border-b border-border px-3 py-2.5 transition-colors duration-700 hover:bg-muted/50 @2xl:items-center",
        lit && "bg-amber-100/70 dark:bg-amber-900/30",
      )}
      onClick={() => onOpen(task)}
      onKeyDown={(event) => {
        if (event.key === "Enter") onOpen(task);
      }}
    >
      <span className="flex h-5 shrink-0 items-center @2xl:h-auto">
        <StateIcon task={task} working={workingOf?.(task) ?? false} />
      </span>
      {/* Beside answer buttons the text keeps a readable width; past it they wrap below. */}
      <div className={cn("flex-1", task.needs_you ? "min-w-56 @5xl:min-w-96" : "min-w-0")}>
        <div className="flex items-start gap-2 @2xl:items-center">
          <span
            // Two lines in a narrow list, where a one-line cut hides most titles.
            className="line-clamp-2 min-w-0 text-sm break-words @2xl:line-clamp-none @2xl:truncate"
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
              "line-clamp-2 text-xs break-words @2xl:line-clamp-none @2xl:truncate",
              task.needs_you
                ? "font-semibold text-pink-700 dark:text-pink-300"
                : "text-muted-foreground",
            )}
            data-testid={`task-row-subtitle-${task.id}`}
          >
            {subtitle}
          </div>
        )}
        {askContext && (
          <div
            className="line-clamp-2 text-xs break-words text-muted-foreground @2xl:line-clamp-1"
            data-testid={`task-row-ask-context-${task.id}`}
          >
            {askContext}
          </div>
        )}
        {hasDetails && (
          <div
            className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-1.5 text-xs text-muted-foreground"
            data-testid={`task-row-details-${task.id}`}
          >
            {details.length > 0 && <span className="min-w-0 truncate">{details.join(" · ")}</span>}
            {handOff && details.length > 0 && <span aria-hidden="true">·</span>}
            {handOff && (
              <span
                className="min-w-0 truncate"
                title={handOff}
                data-testid={`task-row-hand-off-${task.id}`}
              >
                {handOff}
              </span>
            )}
            {task.task_project && <ProjectLink task={task} project={task.task_project} />}
            {extra != null && (
              <span className="min-w-0 truncate" data-testid={`task-row-extra-${task.id}`}>
                {extra}
              </span>
            )}
          </div>
        )}
        <div
          className="mt-0.5 flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground @2xl:hidden"
          data-testid={`task-row-meta-${task.id}`}
        >
          {task.agent_id && <AgentMark icon={task.agent_icon} builtin={task.agent_builtin} />}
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
      {task.needs_you && <AnswerInPlace task={asked} inline />}
      {/* Long flags take a line under the text, so they never squeeze the title or, in a
          wide list, move the columns. Short ones sit in the row itself. */}
      <div
        className={cn(
          "contents",
          flagsBelow && "order-last flex min-w-0 basis-full flex-wrap gap-2 pl-7",
        )}
        data-testid={`task-row-flags-${task.id}`}
      >
        {task.paused === "budget" && (
          <span
            className={cn(
              FLAG_CLASS,
              "bg-sky-50 text-sky-800 dark:bg-sky-950/40 dark:text-sky-300",
            )}
            data-testid={`task-row-paused-${task.id}`}
          >
            {PAUSED_BUDGET_LABEL}
          </span>
        )}
        {task.stuck && (
          <span
            className={cn(
              FLAG_CLASS,
              "min-w-0 shrink whitespace-normal break-words",
              RED_FLAG_CLASS,
            )}
            title={task.stuck_reason ?? undefined}
            data-testid={`task-row-stuck-${task.id}`}
          >
            {task.stuck_reason ? `Stuck: ${task.stuck_reason}` : "Stuck"}
          </span>
        )}
        {overdue && (
          <span
            className={cn(FLAG_CLASS, RED_FLAG_CLASS)}
            data-testid={`task-row-overdue-${task.id}`}
          >
            Overdue
          </span>
        )}
      </div>
      {/* One unit, so when it wraps below a question's answers it stays at the right,
          under the other rows' columns. A narrow list shows them in the meta line instead. */}
      <div
        className="ml-auto hidden shrink-0 items-center gap-3 @2xl:flex"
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
        {/* Fits names of about 24 characters; the tooltip covers longer ones. */}
        <span
          className="flex w-52 items-center gap-1.5 text-xs"
          data-testid={`task-row-agent-${task.id}`}
        >
          {task.agent_id && <AgentMark icon={task.agent_icon} builtin={task.agent_builtin} />}
          <span className="truncate" title={task.agent ?? undefined}>
            {task.agent ?? ""}
          </span>
        </span>
        <span
          className={cn(
            "w-14 whitespace-nowrap text-right text-xs",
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
