import { ListChecksIcon } from "lucide-react";
import { useMemo, useState } from "react";

import { useViewerId } from "@/hooks/useViewerId";
import { type GlobalTask, projectTasksScope } from "@/lib/globalTasksApi";
import { useNavigate } from "@/lib/routing";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { TaskList, useTaskList } from "@/pages/globalTasks/TaskList";
import { groupTasks } from "@/pages/globalTasks/taskGrouping";

/**
 * A project page's List: the Tasks page's list, filtered to the project. A ticket opens on
 * this board; the agent task the project realizes opens in the viewer's chat with that agent.
 */
export function ProjectTaskList({ projectId }: { projectId: string }) {
  const navigate = useNavigate();
  const viewerId = useViewerId();
  // A year of Done tasks starts folded, as on the Tasks page.
  const [doneOpen, setDoneOpen] = useState(false);
  const { data, error, isLoading } = useTaskList(projectTasksScope(projectId));
  const groups = useMemo(() => groupTasks(data?.data ?? [], "state", data?.recovery_asks), [data]);
  const open = (task: GlobalTask) => void openGlobalTask(task, navigate);
  return (
    <div
      data-testid="project-task-list"
      className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4 pb-4"
    >
      <div className="mx-auto w-full max-w-3xl">
        {isLoading ? (
          <p className="text-sm text-muted-foreground">Loading tasks…</p>
        ) : error ? (
          <p role="alert" className="text-sm text-destructive">
            {error instanceof Error ? error.message : "Couldn't load tasks"}
          </p>
        ) : (data?.data.length ?? 0) === 0 ? (
          <div
            data-testid="project-task-list-empty"
            className="flex flex-col items-center gap-1.5 px-6 pt-32 text-center"
          >
            <ListChecksIcon aria-hidden className="mb-1.5 size-6 text-muted-foreground" />
            <p className="text-ui font-medium">No tasks yet</p>
          </div>
        ) : (
          <TaskList
            groups={groups}
            grouping="state"
            onOpen={open}
            context={{ viewerId }}
            doneFold={{ open: doneOpen, onOpenChange: setDoneOpen }}
          />
        )}
      </div>
    </div>
  );
}
