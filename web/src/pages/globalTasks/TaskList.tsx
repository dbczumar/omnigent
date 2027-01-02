import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDownIcon, ChevronRightIcon } from "lucide-react";
import { type ReactNode, useMemo, useState } from "react";

import { useTaskFiledUpdates } from "@/hooks/useTaskFiledUpdates";
import { useTaskWorkerUpdates } from "@/hooks/useTaskWorkerUpdates";
import {
  type GlobalTask,
  globalTaskKeys,
  listTasks,
  type TaskListScope,
} from "@/lib/globalTasksApi";
import { cn } from "@/lib/utils";
import { SubTaskCount, SubTaskToggle, subTaskCount } from "@/pages/globalTasks/SubTaskParts";
import {
  NO_ROW_CONTEXT,
  SUBTASK_INDENT_PX,
  TASK_ROW_GRID,
  TaskRow,
  type TaskRowContext,
  questionSentence,
  shortQuestion,
} from "@/pages/globalTasks/TaskRow";
import { usePrefetchTaskRowMoves } from "@/pages/globalTasks/TaskRowMenu";
import { type RowState, TaskStateIcon } from "@/pages/globalTasks/TaskStateIcon";
import { type GroupBy, recoveryKey, type TaskGroups } from "@/pages/globalTasks/taskGrouping";
import { ProjectRowIcon } from "@/shell/ProjectPicker";

export { SUBTASK_INDENT_PX, TASK_ROW_GRID, TaskRow, questionSentence, shortQuestion };
export type { TaskRowContext };

/** Fast fallback poll so agent-created tasks appear within <= 2s even without a stream push. */
const TASK_LIST_REFETCH_MS = 2_000;

/** The one query behind every task list: the Tasks page, an agent's Tasks tab, a project page. */
export function useTaskList(scope: TaskListScope | null) {
  const queryClient = useQueryClient();
  const queryKey = globalTaskKeys.scope(scope ?? { doneDays: 0, project: "" });
  const query = useQuery({
    queryKey,
    queryFn: ({ signal }) => listTasks(scope as TaskListScope, signal),
    enabled: scope != null,
    refetchInterval: TASK_LIST_REFETCH_MS,
    refetchOnMount: "always",
  });
  useTaskWorkerUpdates(queryKey, scope != null ? query.data?.data : undefined);
  // A task filed or moved on this board shows now; the poll stays as the fallback.
  useTaskFiledUpdates(() => {
    void queryClient.invalidateQueries({ queryKey, exact: true }, { cancelRefetch: false });
  });
  return query;
}

/** Per-row additions a host passes in, so every list renders the same row. */
/**
 * Grouped tasks, as every task list shows them: Needs you on top, then the active groups,
 * then Done folded away. The rows lay out by the list's own width, not the screen's, so a
 * side panel gets the same compact rows a phone does.
 */
export function TaskList({
  groups: allGroups,
  lit = null,
  needsYouLead = null,
  hiddenTaskIds,
  onOpen,
  context: hostContext = NO_ROW_CONTEXT,
  doneFold,
}: {
  groups: TaskGroups;
  /** How the groups were made; every section heads the same way whatever it is. */
  grouping: GroupBy;
  /** Other things waiting on the viewer, such as tool approvals, shown first under Needs you. */
  needsYouLead?: { count: number; content: ReactNode } | null;
  /** The row to light up, as a just-filed task. */
  lit?: string | null;
  /** Tasks a host shows elsewhere, left out of every group here. */
  hiddenTaskIds?: ReadonlySet<string>;
  onOpen: (task: GlobalTask) => void;
  context?: TaskRowContext;
  /** Whether Done is unfolded, for a host that needs to know; the list keeps it otherwise. */
  doneFold?: { open: boolean; onOpenChange: (open: boolean) => void };
}) {
  const groups = useMemo(() => {
    if (!hiddenTaskIds?.size) return allGroups;
    const shown = (task: GlobalTask) => !hiddenTaskIds.has(task.id);
    return {
      ...allGroups,
      needsYou: allGroups.needsYou.filter(shown),
      active: allGroups.active
        .map((group) => ({ ...group, tasks: group.tasks.filter(shown) }))
        .filter((group) => group.tasks.length > 0),
      done: allGroups.done.filter(shown),
    };
  }, [allGroups, hiddenTaskIds]);
  const context = useMemo(
    () => ({
      ...hostContext,
      recoveryOf: (task: GlobalTask) => groups.recoveries.get(recoveryKey(task)) ?? null,
    }),
    [hostContext, groups.recoveries],
  );
  const [ownDoneOpen, setOwnDoneOpen] = useState(false);
  const { open: doneOpen, onOpenChange: setDoneOpen } = doneFold ?? {
    open: ownDoneOpen,
    onOpenChange: setOwnDoneOpen,
  };
  // Only the rows on show read their boards' stages: not a hook that just counts tasks, nor a
  // folded Done.
  usePrefetchTaskRowMoves([
    ...groups.needsYou,
    ...groups.active.flatMap((group) => group.tasks),
    ...(doneOpen ? groups.done : []),
  ]);
  // Canceled tasks fold in with Done but weren't done, so the count leaves them out.
  const doneCount = groups.done.filter((task) => !task.canceled).length;
  return (
    <div className="@container flex flex-col gap-[18px]" data-testid="global-tasks-list">
      {(groups.needsYou.length > 0 || needsYouLead != null) && (
        <TaskGroup
          id="needs-you"
          title="Needs you"
          state="needs-you"
          count={groups.needsYou.length + (needsYouLead?.count ?? 0)}
        >
          {needsYouLead?.content}
          {groups.needsYou.map((task) => (
            <TaskRowWithSubTasks
              key={`${task.project_id}:${task.id}`}
              task={task}
              lit={task.id === lit}
              onOpen={onOpen}
              context={context}
            />
          ))}
        </TaskGroup>
      )}
      {groups.active.map((group) => (
        <TaskGroup
          key={group.key}
          id={`group-${group.key}`}
          title={group.title}
          state={group.state}
          icon={
            group.kind === "project" ? (
              <ProjectRowIcon className="size-[15px]" />
            ) : group.kind === "agent" ? (
              // Keeps the title in line with the other groups' titles.
              <span aria-hidden="true" className="size-[15px] shrink-0" />
            ) : undefined
          }
          count={group.tasks.length}
        >
          {group.tasks.map((task) => (
            <TaskRowWithSubTasks
              key={`${task.project_id}:${task.id}`}
              task={task}
              lit={task.id === lit}
              onOpen={onOpen}
              context={context}
            />
          ))}
        </TaskGroup>
      ))}
      {groups.done.length > 0 && (
        <TaskGroup
          id="done"
          testId="global-tasks-done"
          title="Done"
          state="done"
          count={doneCount}
          muted
          open={doneOpen}
          onOpenChange={setDoneOpen}
        >
          {groups.done.map((task) => (
            <TaskRowWithSubTasks
              key={`${task.project_id}:${task.id}`}
              task={task}
              onOpen={onOpen}
              context={context}
            />
          ))}
        </TaskGroup>
      )}
    </div>
  );
}

/** A group: a quiet bar with its icon and count, which folds the rows under it. */
function TaskGroup({
  id,
  testId = `global-tasks-${id}`,
  title,
  state,
  icon,
  count,
  muted = false,
  open: controlledOpen,
  onOpenChange,
  children,
}: {
  id: string;
  testId?: string;
  title: string;
  state: RowState;
  /** Replaces the state icon, for a project or agent group, which mixes states. */
  icon?: ReactNode;
  count: number;
  /** Done's bar: no fill, gray text. */
  muted?: boolean;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  children: ReactNode;
}) {
  const [ownOpen, setOwnOpen] = useState(true);
  const open = controlledOpen ?? ownOpen;
  const setOpen = onOpenChange ?? setOwnOpen;
  const Chevron = open ? ChevronDownIcon : ChevronRightIcon;
  return (
    <section className="flex flex-col" data-testid={testId}>
      <h2 className="m-0">
        <button
          type="button"
          className={cn(
            "flex h-[34px] w-full items-center gap-2 rounded-lg pr-2.5 pl-1.5 text-left text-sm font-semibold",
            muted ? "text-muted-foreground hover:bg-muted" : "bg-muted text-foreground",
          )}
          aria-expanded={open}
          aria-label={`${title}, ${count}`}
          data-testid={`task-group-toggle-${id}`}
          onClick={() => setOpen(!open)}
        >
          <Chevron className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          {icon === undefined ? <TaskStateIcon state={state} /> : icon}
          <span>{title}</span>
          <span className="font-normal text-muted-foreground tabular-nums">{count}</span>
        </button>
      </h2>
      {open && <div className="flex flex-col">{children}</div>}
    </section>
  );
}

/**
 * A task row with its sub-tasks under it while the arrow has them open. Each sub-task is a row
 * of its own one step in, so it takes the same columns and opens the same way.
 */
function TaskRowWithSubTasks({
  task,
  lit = false,
  onOpen,
  context,
}: {
  task: GlobalTask;
  lit?: boolean;
  onOpen: (task: GlobalTask) => void;
  context: TaskRowContext;
}) {
  const [subTasksOpen, setSubTasksOpen] = useState(false);
  const count = subTaskCount(task);
  // Close when the last live sub-task goes, so a later one doesn't reopen the list by itself.
  if (count == null && subTasksOpen) setSubTasksOpen(false);
  return (
    <>
      <TaskRow
        task={task}
        lit={lit}
        onOpen={onOpen}
        context={context}
        leading={
          count != null ? (
            <SubTaskToggle task={task} open={subTasksOpen} onOpenChange={setSubTasksOpen} />
          ) : null
        }
        titleAfter={
          count != null ? <SubTaskCount task={task} done={count.done} total={count.total} /> : null
        }
      />
      {count != null &&
        subTasksOpen &&
        (task.sub_tasks ?? [])
          // Same rows the count covers, so "1/3" never opens onto four.
          .filter((subTask) => !subTask.canceled)
          .map((subTask) => (
            <TaskRow
              key={`${subTask.project_id}:${subTask.id}`}
              task={subTask}
              onOpen={onOpen}
              context={context}
              depth={1}
            />
          ))}
    </>
  );
}
