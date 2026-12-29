import type { GlobalTask } from "@/lib/globalTasksApi";
import { getOmniAgentThread } from "@/lib/omniAgentsApi";
import { openTasksTab } from "@/store/sessionTasksActions";
import { focusNextAgentThread, openTask as focusTask, showTaskDetail } from "@/store/taskFocus";

/**
 * Where a Tasks page row goes. A task on an agent's board opens in the viewer's thread
 * with that agent, focused on the task with its detail in the Tasks tab, so the agent's
 * board stays internal. Before that thread exists, a new chat with the agent starts it.
 * A project task opens on its project's page, as does an agent's task when its thread
 * can't be read.
 */
export async function openGlobalTask(
  task: GlobalTask,
  navigate: (to: string) => void,
): Promise<void> {
  const onItsBoard = () => {
    if (task.number != null) navigate(`/projects/${task.project_id}/T-${task.number}`);
  };
  if (!task.agent_id) {
    onItsBoard();
    return;
  }
  let conversationId: string | null;
  try {
    conversationId = (await getOmniAgentThread(task.agent_id)).conversation_id;
  } catch {
    // An agent the viewer can't chat with, such as one shared only through its board, keeps
    // its task there; a new chat by name could open the viewer's own agent of that name.
    onItsBoard();
    return;
  }
  const focused = {
    projectId: task.project_id,
    ticketId: task.id,
    number: task.number ?? null,
    title: task.title,
  };
  if (!conversationId) {
    // The new chat becomes the thread once its first message is sent; the shell focuses it then.
    focusNextAgentThread(task.agent_id, focused);
    // Named by id too, so an agent shared with the viewer isn't a same-named one of theirs.
    navigate(
      `/?project=${encodeURIComponent(task.project_name)}&agent=${encodeURIComponent(task.agent_id)}`,
    );
    return;
  }
  focusTask(conversationId, focused);
  showTaskDetail(conversationId);
  openTasksTab(conversationId);
  navigate(`/c/${encodeURIComponent(conversationId)}`);
}
