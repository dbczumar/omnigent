import { useState } from "react";
import { RenderErrorBoundary } from "@/components/RenderErrorBoundary";
import { type FocusedTaskRef, useNextAgentThreadFocus } from "@/store/taskFocus";
import { MobileHeaderActionsPortal } from "../MobileHeaderControlsSlot";
import { MobilePanelDrawer } from "../MobilePanelDrawer";
import { AgentTasksPanel, useAgentTasksWaitingCount } from "./AgentTasksPanel";
import { MobileAgentTasksButton } from "./MobileAgentTasksButton";
import { useBoardAgent } from "./useBoardAgent";

/** On a phone, an agent's empty chat opens its Tasks the way its thread does. */
export function MobileAgentLandingTasks({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState(false);
  const waiting = useAgentTasksWaitingCount(projectId);
  // Each time a task is queued for the agent's first thread, the sheet opens on it once, so
  // closing it stays closed until the viewer opens the agent on a task again. Every queuing
  // stores a fresh object, so identity tells a new click from a re-render.
  const pending = useNextAgentThreadFocus(useBoardAgent(projectId)?.id);
  const [shownFor, setShownFor] = useState<FocusedTaskRef | null>(null);
  if (pending !== null && pending !== shownFor) {
    setShownFor(pending);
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
