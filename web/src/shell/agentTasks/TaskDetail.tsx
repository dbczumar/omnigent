// One task opened from an agent chat: a task is a ticket, so this is the board's ticket panel,
// without the board around it. Closing goes back to the chat's tasks.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeftIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { canEditBoard, factoryKeys, getFactorySettings } from "@/lib/factoryApi";
import {
  agentBoardScope,
  globalTaskKeys,
  type GlobalTaskList,
  listTasks,
} from "@/lib/globalTasksApi";
import type { FocusedTaskRef } from "@/lib/taskFocusHint";
import { FactoryTicketPanel } from "@/projectHome/FactoryTicketPanel";
import { projectHomePath } from "@/projectHome/projectHomeNavigation";
import { useBoardAgent } from "./useBoardAgent";
import { listedTaskState } from "./taskState";

export { formatTargetDate } from "./taskDates";
export { type TaskState, taskState } from "./taskState";

const NO_EXPANSION = () => {};

export function TaskDetail({
  projectId,
  ticketId,
  onBack,
  backLabel: backTo,
  onOpenTask,
}: {
  projectId: string;
  ticketId: string;
  /** Back to the task this was opened from, or else to the task list. */
  onBack: () => void;
  /** Where back goes: the task list, or the title of the task this was opened from. */
  backLabel?: string;
  /** Opens a sub-task in this detail's place. */
  onOpenTask?: (task: FocusedTaskRef) => void;
}) {
  // A task saved without a title still needs a named way back.
  const backLabel = backTo === undefined ? "Tasks" : backTo || "Back";
  const settings = useQuery({
    queryKey: factoryKeys.settings(projectId),
    queryFn: () => getFactorySettings(projectId),
  });
  const agent = useBoardAgent(projectId);
  // The task's row in the agent's Tasks list, under whichever filter listed it, so the
  // detail's state reads the same as the row it was opened from. Keeping the default list
  // loaded (as its waiting count does) covers a task opened from elsewhere.
  const queryClient = useQueryClient();
  const mine = useQuery({
    queryKey: globalTaskKeys.scope(agentBoardScope(projectId)),
    queryFn: ({ signal }) => listTasks(agentBoardScope(projectId), signal),
    enabled: !!agent,
  });
  // A big board's list can take seconds, and until it answers the Tasks page's row the person
  // just opened says whether anyone has started. Only until then: an unwatched Tasks page list
  // isn't refetched, so afterwards it could hide fresher state, such as a new question.
  const tasksPageLists =
    agent && mine.isPending
      ? queryClient
          .getQueriesData<GlobalTaskList>({
            queryKey: globalTaskKeys.all,
            predicate: ({ queryKey }) => queryKey.length === 3,
          })
          .map(([, data]) => data)
      : [];
  const listedTask = [
    mine.data,
    ...queryClient
      .getQueriesData<GlobalTaskList>({ queryKey: ["global-tasks", "board", projectId] })
      .map(([, data]) => data),
    ...tasksPageLists,
  ]
    .flatMap((list) => list?.data ?? [])
    .find((task) => task.id === ticketId);
  // Waiting on the agent too keeps the panel from showing the board's roles first, then Omni.
  if (!settings.data || agent === undefined) {
    return (
      <div data-testid="task-detail" className="flex flex-col items-start gap-3 p-4 text-sm">
        <Button
          variant="ghost"
          size="sm"
          className="-ml-2 max-md:min-h-10"
          data-testid="factory-ticket-back"
          onClick={onBack}
        >
          <ChevronLeftIcon aria-hidden />
          <span className="max-w-48 truncate">{backLabel}</span>
        </Button>
        {settings.isError ? (
          <div role="alert" className="text-muted-foreground">
            Couldn’t load this task.
            <Button variant="ghost" size="xs" onClick={() => void settings.refetch()}>
              Try again
            </Button>
          </div>
        ) : (
          <p className="text-muted-foreground">Loading…</p>
        )}
      </div>
    );
  }
  const level = settings.data.permission_level ?? 0;
  return (
    <div data-testid="task-detail" className="flex min-h-0 min-w-0 flex-1 flex-col">
      <FactoryTicketPanel
        projectId={projectId}
        ticketId={ticketId}
        kinds={settings.data.work_rules?.kinds}
        stages={settings.data.stages.stages}
        stageSettingsFingerprint={settings.data.stage_settings_fingerprint}
        canEdit={canEditBoard(level)}
        ownerHandoffsAvailable={settings.data.ticket_owner_handoffs === true}
        permissionLevel={level}
        agent={agent}
        listedState={listedTask && listedTaskState(listedTask)}
        listedHandOff={listedTask?.hand_off}
        onOpenTicket={onOpenTask}
        boardHref={projectHomePath(agent?.name ?? "", projectId)}
        expanded={false}
        onExpandedChange={NO_EXPANSION}
        onClose={onBack}
        backLabel={backLabel}
      />
    </div>
  );
}
