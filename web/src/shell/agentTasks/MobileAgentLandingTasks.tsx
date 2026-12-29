import { useState } from "react";
import { RenderErrorBoundary } from "@/components/RenderErrorBoundary";
import { MobileHeaderActionsPortal } from "../MobileHeaderControlsSlot";
import { MobilePanelDrawer } from "../MobilePanelDrawer";
import { AgentTasksPanel, useAgentTasksWaitingCount } from "./AgentTasksPanel";
import { MobileAgentTasksButton } from "./MobileAgentTasksButton";

/** On a phone, an agent's empty chat opens its Tasks the way its thread does. */
export function MobileAgentLandingTasks({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState(false);
  const waiting = useAgentTasksWaitingCount(projectId);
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
