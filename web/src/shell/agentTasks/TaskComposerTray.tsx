// The pink tray above the composer while a chat is focused on a task. The title opens the
// task's detail; × ends the focus, except in a chat about the task itself, where a back button
// goes to the agent's main thread instead. Same thread, same composer.
import { useEffect, useMemo } from "react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { isDesktopLayout } from "@/hooks/useIsMobileViewport";
import {
  useIsOmniAgentThread,
  useOmniAgentThreadAgent,
  useOmniAgentThreadId,
  useTaskChatTask,
} from "@/hooks/useIsOmniAgentThread";
import { getTicket } from "@/lib/factoryApi";
import { agentDestination, getOmniAgentThread, type OmniAgent } from "@/lib/omniAgentsApi";
import { useNavigate, useSearchParams } from "@/lib/routing";
import { openAgentTask } from "@/pages/globalTasks/openGlobalTask";
import { openTasksTab } from "@/store/sessionTasksActions";
import {
  backFromTaskDetail,
  clearTaskFocus,
  getFocusedTask,
  hideTaskDetail,
  openTask,
  openTaskFromTask,
  showTaskDetail,
  useFocusedTask,
  useTaskBackTarget,
  useTaskDetailHostedByPanel,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { useTabsSidebar } from "../useTabsSidebar";
import { TaskDetail } from "./TaskDetail";
import { TaskFocusTray } from "./TaskFocusTray";

/** Query parameter that focuses the chat it opens on a task: `<project id>:<ticket id>`. */
export const TASK_FOCUS_PARAM = "task";

/**
 * Whether the desktop rail's agent Tasks tab hosts *conversationId*'s task detail. Everywhere
 * else the detail opens over the chat, from the tray, so exactly one surface shows it.
 */
export function useTaskDetailInRail(conversationId: string | null): boolean {
  const agentThread = useIsOmniAgentThread(conversationId);
  const tabsSidebar = useTabsSidebar();
  return agentThread && !tabsSidebar && isDesktopLayout();
}

export function TaskComposerTray({ conversationId }: { conversationId: string | null }) {
  const task = useFocusedTask(conversationId);
  const railHostsDetail = useTaskDetailInRail(conversationId);
  const detailShown = useTaskDetailShown(conversationId);
  const panelHostsDetail = useTaskDetailHostedByPanel(conversationId);
  const taskChat = useTaskChatTask(conversationId);
  const chatAgent = useOmniAgentThreadAgent(conversationId);
  // A chat about one task is focused on it wherever it opens, such as on another device,
  // and again once a different task it showed is closed.
  useEffect(() => {
    if (!conversationId || !taskChat) return;
    if (getFocusedTask(conversationId)?.ticketId === taskChat.ticketId) return;
    let cancelled = false;
    getTicket(taskChat.projectId, taskChat.ticketId).then(
      (ticket) => {
        if (cancelled || getFocusedTask(conversationId)) return;
        openTask(conversationId, {
          projectId: taskChat.projectId,
          ticketId: ticket.id,
          number: ticket.number ?? null,
          title: ticket.title,
        });
      },
      () => {
        // Unreadable now: the chat goes on without the tray.
      },
    );
    return () => {
      cancelled = true;
    };
  }, [conversationId, taskChat, task?.ticketId]);
  const backTarget = useTaskBackTarget(conversationId);
  if (!conversationId || !task) return null;
  // The agent's main thread, kept open beside the task's chat: the chat about the task is one
  // way in, and this goes back out without ending it.
  const backToAgent = taskChat && chatAgent ? <BackToAgentThread agent={chatAgent} /> : undefined;
  const openDetail = () => {
    showTaskDetail(conversationId);
    if (railHostsDetail) openTasksTab(conversationId);
  };
  return (
    <>
      <TaskFocusTray
        task={task}
        // A chat about one task stays about it.
        onEnd={
          taskChat?.ticketId === task.ticketId ? undefined : () => clearTaskFocus(conversationId)
        }
        onOpen={openDetail}
        backTo={backToAgent}
      />
      {/* Where no agent Tasks tab can host it, the detail opens over the chat, however it was
          opened: from a list, a reply's link, or the tray. */}
      <Dialog
        open={detailShown && !railHostsDetail && !panelHostsDetail}
        onOpenChange={(open) => {
          if (!open) hideTaskDetail(conversationId);
        }}
      >
        <DialogContent
          className="flex h-[85dvh] flex-col overflow-hidden p-0 sm:max-w-xl"
          aria-describedby={undefined}
          // The panel's own back button closes it; a corner X would sit over its header actions.
          showCloseButton={false}
        >
          <DialogTitle className="sr-only">{task.title}</DialogTitle>
          <TaskDetail
            key={`${task.projectId}:${task.ticketId}`}
            projectId={task.projectId}
            ticketId={task.ticketId}
            onBack={() => backFromTaskDetail(conversationId)}
            backLabel={backTarget?.title}
            onOpenTask={(next) => openTaskFromTask(conversationId, next)}
          />
        </DialogContent>
      </Dialog>
    </>
  );
}

/** Goes from a chat about a task back to its agent's thread; the rest of the tray stays put. */
function BackToAgentThread({ agent }: { agent: OmniAgent }) {
  // Kept out of the tray itself: the tray renders wherever a chat does, not always in a router.
  const navigate = useNavigate();
  return (
    <Button
      variant="ghost"
      size="sm"
      className="-mr-1 shrink-0"
      onClick={() => {
        void getOmniAgentThread(agent.id, { peek: true })
          .then(
            (thread) => thread.conversation_id,
            () => null,
          )
          .then((threadId) => navigate(agentDestination(agent, threadId)));
      }}
    >
      {`← Back to ${agent.name}`}
    </Button>
  );
}

function parseTaskParam(value: string | null): { projectId: string; ticketId: string } | null {
  const match = value ? /^([A-Za-z0-9_-]+):([A-Za-z0-9_-]+)$/.exec(value) : null;
  return match ? { projectId: match[1]!, ticketId: match[2]! } : null;
}

/**
 * Show the task a `?task=` link names: its detail beside the chat, for a task of the agent the
 * chat is with, else the chat focused on it. Then drop the parameter so a reload or a later
 * focus change isn't overridden by it.
 */
export function useTaskFocusLink(conversationId: string | null): void {
  const [search, setSearch] = useSearchParams();
  const navigate = useNavigate();
  const agentId = useOmniAgentThreadId(conversationId);
  const raw = search.get(TASK_FOCUS_PARAM);
  const linked = useMemo(() => parseTaskParam(raw), [raw]);
  useEffect(() => {
    if (!conversationId || !linked) return;
    let cancelled = false;
    const dropParam = () =>
      setSearch(
        (current) => {
          const next = new URLSearchParams(current);
          next.delete(TASK_FOCUS_PARAM);
          return next;
        },
        { replace: true },
      );
    getTicket(linked.projectId, linked.ticketId).then(
      (ticket) => {
        if (cancelled) return;
        dropParam();
        if (ticket.id !== linked.ticketId) return;
        const task = {
          projectId: linked.projectId,
          ticketId: ticket.id,
          number: ticket.number ?? null,
          title: ticket.title,
        };
        const focusHere = () => openTask(conversationId, task);
        if (agentId !== linked.projectId) {
          focusHere();
          return;
        }
        openAgentTask({ id: agentId }, task, navigate, conversationId).catch(() => {
          if (!cancelled) focusHere();
        });
      },
      () => {
        if (!cancelled) dropParam();
      },
    );
    return () => {
      cancelled = true;
    };
  }, [conversationId, linked, setSearch, agentId, navigate]);
}
