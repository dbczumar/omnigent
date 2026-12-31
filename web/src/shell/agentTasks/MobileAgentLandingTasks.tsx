import { useState } from "react";
import { RenderErrorBoundary } from "@/components/RenderErrorBoundary";
import { useNextAgentThreadFocus } from "@/store/taskFocus";
import { MobileHeaderActionsPortal } from "../MobileHeaderControlsSlot";
import { MobilePanelDrawer } from "../MobilePanelDrawer";
import { AgentTasksPanel, useAgentTasksWaitingCount } from "./AgentTasksPanel";
import { MobileAgentTasksButton } from "./MobileAgentTasksButton";
import { useBoardAgent } from "./useBoardAgent";

/** On a phone, an agent's empty chat opens its Tasks the way its thread does. */
export function MobileAgentLandingTasks({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState(false);
  const waiting = useAgentTasksWaitingCount(projectId);
  // A task the agent's first thread will open on opens the sheet on it, once per task, so
  // closing it stays closed.
  const pending = useNextAgentThreadFocus(useBoardAgent(projectId)?.id);
  const pendingKey = pending ? `${pending.projectId}:${pending.ticketId}` : null;
  const [shownFor, setShownFor] = useState<string | null>(null);
  if (pendingKey !== null && pendingKey !== shownFor) {
    setShownFor(pendingKey);
    setOpen(true);
  }
  return (
    <>
      <MobileHeaderActionsPortal>
        <MobileAgentTasksButton waiting={waiting} onClick={() => setOpen(true)} />
      </MobileHeaderActionsPortal>
      <MobilePanelDrawer
        open={open}
        title="Tasks"
        onClose={() => setOpen(false)}
        testId="agent-landing-tasks-drawer"
      >
        <RenderErrorBoundary name="agent tasks" resetKey={projectId}>
          <AgentTasksPanel projectId={projectId} conversationId={null} />
        </RenderErrorBoundary>
      </MobilePanelDrawer>
    </>
  );
}
