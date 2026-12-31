// A link into a person's thread with an agent can name one of the agent's tasks,
// `/c/<thread>?task=T-4`, so a hand-over from another agent opens the chat on that task.
import { useEffect, useRef } from "react";
import { create } from "zustand";
import { ApiError } from "@/lib/apiError";
import { getTicket, getTicketByNumber } from "@/lib/factoryApi";
import { useReplaceSearchParams, useSearchParams } from "@/lib/routing";
import { openTasksTab } from "@/store/sessionTasksActions";
import { openTask as focusTask, showTaskDetail } from "@/store/taskFocus";

export const TASK_LINK_PARAM = "task";
const TASK_REF = /^T-[1-9][0-9]{0,14}$/;

/** Per chat, the task its link named that turned out not to exist. */
const useMissingTaskLinks = create<Record<string, string>>(() => ({}));

/**
 * The task *conversationId*'s link names, while that task is known not to exist on the
 * agent's board; the chat shows "Task not found" for it instead of opening.
 */
export function useMissingTaskLink(conversationId: string | null | undefined): string | null {
  const [searchParams] = useSearchParams();
  const missing = useMissingTaskLinks((links) => (conversationId ? links[conversationId] : null));
  return missing && missing === searchParams.get(TASK_LINK_PARAM) ? missing : null;
}

function forgetMissingTaskLink(conversationId: string): void {
  useMissingTaskLinks.setState(
    (links) => Object.fromEntries(Object.entries(links).filter(([id]) => id !== conversationId)),
    true,
  );
}

export function resetMissingTaskLinksForTesting(): void {
  useMissingTaskLinks.setState({}, true);
}

/**
 * Focus *conversationId* on the task its URL names on *boardId*, the agent's board, then
 * drop the parameter so a reload or a later visit doesn't refocus it. A task the board
 * answers 404 for keeps the link and is reported by {@link useMissingTaskLink}; one that
 * can't be read for another reason leaves the chat as it was.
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
        forgetMissingTaskLink(conversationId);
        focusTask(conversationId, {
          projectId: boardId,
          ticketId: found.id,
          number: found.number,
          title: ticket.title,
        });
        showTaskDetail(conversationId);
        openTasksTab(conversationId);
      } catch (error) {
        if (controller.signal.aborted) return;
        if (error instanceof ApiError && error.status === 404) {
          useMissingTaskLinks.setState({ [conversationId]: ref });
          return;
        }
        // Not readable right now: open the chat unfocused.
      }
      if (!controller.signal.aborted) dropParam();
    })();
    return () => controller.abort();
  }, [ref, conversationId, boardId]);
}
