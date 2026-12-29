// One task opened from an agent chat: a task is a ticket, so this is the board's ticket panel,
// without the board around it. Closing goes back to the chat's tasks.
import { useQuery } from "@tanstack/react-query";
import { ChevronLeftIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { canEditBoard, factoryKeys, getFactorySettings } from "@/lib/factoryApi";
import type { FocusedTaskRef } from "@/lib/taskFocusHint";
import { FactoryTicketPanel } from "@/projectHome/FactoryTicketPanel";
import { projectHomePath } from "@/projectHome/projectHomeNavigation";
import { useBoardAgent } from "./useBoardAgent";

export { formatTargetDate } from "./taskDates";
export { type TaskState, taskState } from "./taskState";

const NO_EXPANSION = () => {};

export function TaskDetail({
  projectId,
  ticketId,
  onBack,
  onOpenTask,
}: {
  projectId: string;
  ticketId: string;
  /** Back to the task list. */
  onBack: () => void;
  /** Opens a sub-task in this detail's place. */
  onOpenTask?: (task: FocusedTaskRef) => void;
}) {
  const settings = useQuery({
    queryKey: factoryKeys.settings(projectId),
    queryFn: () => getFactorySettings(projectId),
  });
  const agent = useBoardAgent(projectId);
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
          Tasks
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
        onOpenTicket={onOpenTask}
        boardHref={projectHomePath(agent?.name ?? "", projectId)}
        expanded={false}
        onExpandedChange={NO_EXPANSION}
        onClose={onBack}
        backLabel="Tasks"
      />
    </div>
  );
}
