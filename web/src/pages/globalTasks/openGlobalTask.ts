import type { GlobalTask } from "@/lib/globalTasksApi";
import { getOmniAgent, getOmniAgentTaskChat, TASK_CHAT_PARAM } from "@/lib/omniAgentsApi";
import { openTasksTab } from "@/store/sessionTasksActions";
import { type FocusedTaskRef, openTask as focusTask, showTaskDetail } from "@/store/taskFocus";

/** The new chat with an agent that starts the chat about *ticketId*. */
export function taskChatLandingPath(agent: { id: string; name: string }, ticketId: string): string {
  // Named by id too, so an agent shared with the viewer isn't a same-named one of theirs.
  return (
    `/?project=${encodeURIComponent(agent.name)}&agent=${encodeURIComponent(agent.id)}` +
    `&${TASK_CHAT_PARAM}=${encodeURIComponent(ticketId)}`
  );
}

/**
 * Open the viewer's chat with an agent about one of its tasks, with the task's detail
 * beside it. The first open starts that chat; later ones bring the same chat back. From
 * that chat itself (*from*), the detail opens in place.
 *
 * :param agent: The agent, with its name when the caller has it.
 * :raises: When the task or the agent can't be read by the viewer.
 */
export async function openAgentTaskChat(
  agent: { id: string; name?: string | null },
  task: FocusedTaskRef,
  navigate: (to: string) => void,
  from?: string | null,
): Promise<void> {
  const { conversation_id: chatId } = await getOmniAgentTaskChat(agent.id, task.ticketId);
  if (!chatId) {
    const name = agent.name || (await getOmniAgent(agent.id)).name;
    navigate(taskChatLandingPath({ id: agent.id, name }, task.ticketId));
    return;
  }
  focusTask(chatId, task);
  showTaskDetail(chatId);
  openTasksTab(chatId);
  if (chatId !== from) navigate(`/c/${encodeURIComponent(chatId)}`);
}

/**
 * Where a Tasks page row goes. A task on an agent's board opens in the viewer's chat with
 * that agent about it, so the agent's board stays internal. A project task opens on its
 * project's page, as does an agent's task the viewer can't chat about.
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
  try {
    await openAgentTaskChat(
      { id: task.agent_id, name: task.project_name },
      {
        projectId: task.project_id,
        ticketId: task.id,
        number: task.number ?? null,
        title: task.title,
      },
      navigate,
    );
  } catch {
    // An agent the viewer can't chat with, such as one shared only through its board, keeps
    // its task there; a new chat by name could open the viewer's own agent of that name.
    onItsBoard();
  }
}
