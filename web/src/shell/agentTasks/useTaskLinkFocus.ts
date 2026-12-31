// A link into a person's thread with an agent can name one of the agent's tasks,
// `/c/<thread>?task=<project id>:<ticket id>`, so a hand-over from another agent shows that
// task's detail beside the chat, and its own chat is only started from the detail.
import { useEffect, useRef } from "react";
import { getTicket, getTicketByNumber } from "@/lib/factoryApi";
import { useReplaceSearchParams, useSearchParams } from "@/lib/routing";
import { openTasksTab } from "@/store/sessionTasksActions";
import { openTask as focusTask, showTaskDetail } from "@/store/taskFocus";

export const TASK_LINK_PARAM = "task";
const TASK_REF = /^T-[1-9][0-9]{0,14}$/;

/**
 * Focus *conversationId* on the task its URL names on *boardId*, the agent's board, then
 * drop the parameter so a reload or a later visit doesn't refocus it. A task that isn't on
 * that board, or can't be read, leaves the chat as it was.
 */
export function useTaskLinkFocus(
  conversationId: string | null | undefined,
  boardId: string | null,
): void {
  const [searchParams] = useSearchParams();
  const replaceSearchParams = useReplaceSearchParams();
  const ref = searchParams.get(TASK_LINK_PARAM);
  // Read when the lookup ends, so a query or history change meanwhile doesn't restart it.
  const latest = useRef({ searchParams, replaceSearchParams });
  latest.current = { searchParams, replaceSearchParams };

  useEffect(() => {
    if (!ref || !conversationId || !boardId) return undefined;
    const controller = new AbortController();
    const dropParam = () => {
      const next = new URLSearchParams(latest.current.searchParams);
      next.delete(TASK_LINK_PARAM);
      latest.current.replaceSearchParams(next);
    };
    if (!TASK_REF.test(ref)) {
      dropParam();
      return undefined;
    }
    void (async () => {
      try {
        const found = await getTicketByNumber(boardId, ref, controller.signal);
        const ticket = await getTicket(boardId, found.id);
        if (controller.signal.aborted) return;
        focusTask(conversationId, {
          projectId: boardId,
          ticketId: found.id,
          number: found.number,
          title: ticket.title,
        });
        showTaskDetail(conversationId);
        openTasksTab(conversationId);
      } catch {
        // Not on this agent's board, or not readable by this person: open the chat unfocused.
      }
      if (!controller.signal.aborted) dropParam();
    })();
    return () => controller.abort();
  }, [ref, conversationId, boardId]);
}
