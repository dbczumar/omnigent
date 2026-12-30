// The pink tray above the composer while a chat is focused on a task. The title opens the
// task's detail; × ends the focus. Same thread, same composer.
import { useEffect, useMemo } from "react";
import { ListTodoIcon, XIcon } from "lucide-react";
import { ComposerTray } from "@/components/composer/ComposerTray";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { isDesktopLayout } from "@/hooks/useIsMobileViewport";
import { useIsOmniAgentThread } from "@/hooks/useIsOmniAgentThread";
import { getTicket } from "@/lib/factoryApi";
import { useSearchParams } from "@/lib/routing";
import { openTasksTab } from "@/store/sessionTasksActions";
import {
  clearTaskFocus,
  hideTaskDetail,
  openTask,
  showTaskDetail,
  useFocusedTask,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { useTabsSidebar } from "../useTabsSidebar";
import { TaskDetail } from "./TaskDetail";

/** Query parameter that focuses the chat it opens on a task: `<project id>:<ticket id>`. */
export const TASK_FOCUS_PARAM = "task";

export function TaskComposerTray({ conversationId }: { conversationId: string | null }) {
  const task = useFocusedTask(conversationId);
  const agentThread = useIsOmniAgentThread(conversationId);
  const tabsSidebar = useTabsSidebar();
  const detailShown = useTaskDetailShown(conversationId);
  if (!conversationId || !task) return null;
  // The desktop rail's agent Tasks tab hosts the detail; anywhere else it opens over the chat.
  const railHostsDetail = agentThread && !tabsSidebar && isDesktopLayout();
  const openDetail = () => {
    showTaskDetail(conversationId);
    if (railHostsDetail) openTasksTab(conversationId);
  };
  return (
    <>
      <ComposerTray
        data-testid="composer-task-tray"
        icon={<ListTodoIcon className="size-3.5 shrink-0" aria-hidden="true" />}
        action={
          <button
            type="button"
            aria-label="Stop chatting about this task"
            className="-mr-1 shrink-0 rounded p-0.5 hover:bg-brand-accent/15"
            onClick={() => clearTaskFocus(conversationId)}
          >
            <XIcon className="size-3.5" aria-hidden="true" />
          </button>
        }
      >
        {/* The number stays whole; only the title gives way to the tray's width. */}
        <span className="flex min-w-0 items-baseline gap-1">
          <span className="shrink-0 whitespace-nowrap">
            {task.number ? `Chatting about T-${task.number} ·` : "Chatting about task"}
          </span>
          <button
            type="button"
            data-testid="composer-task-tray-open"
            title={task.title}
            className="min-w-0 truncate text-left font-semibold hover:underline"
            onClick={openDetail}
          >
            {task.title}
          </button>
        </span>
      </ComposerTray>
      {/* Where no agent Tasks tab can host it, the detail opens over the chat, however it was
          opened: from a list, a reply's link, or the tray. */}
      <Dialog
        open={detailShown && !railHostsDetail}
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
            onBack={() => hideTaskDetail(conversationId)}
            onOpenTask={(next) => openTask(conversationId, next)}
          />
        </DialogContent>
      </Dialog>
    </>
  );
}

function parseTaskParam(value: string | null): { projectId: string; ticketId: string } | null {
  const match = value ? /^([A-Za-z0-9_-]+):([A-Za-z0-9_-]+)$/.exec(value) : null;
  return match ? { projectId: match[1]!, ticketId: match[2]! } : null;
}

/**
 * Focus *conversationId*'s chat on the task a `?task=` link names, then drop the parameter
 * so a reload or a later focus change isn't overridden by it.
 */
export function useTaskFocusLink(conversationId: string | null): void {
  const [search, setSearch] = useSearchParams();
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
        if (ticket.id === linked.ticketId) {
          openTask(conversationId, {
            projectId: linked.projectId,
            ticketId: ticket.id,
            number: ticket.number ?? null,
            title: ticket.title,
          });
        }
        dropParam();
      },
      () => {
        if (!cancelled) dropParam();
      },
    );
    return () => {
      cancelled = true;
    };
  }, [conversationId, linked, setSearch]);
}
