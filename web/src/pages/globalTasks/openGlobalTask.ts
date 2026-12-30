import type { GlobalTask } from "@/lib/globalTasksApi";
import { getOmniAgent, getOmniAgentThread } from "@/lib/omniAgentsApi";
import { currentAgentOf } from "@/pages/globalTasks/taskAgent";
import { openTasksTab } from "@/store/sessionTasksActions";
import {
  type FocusedTaskRef,
  focusNextAgentThread,
  openTask as focusTask,
  showTaskDetail,
} from "@/store/taskFocus";
import { markTaskOpened } from "@/store/taskOpened";

/**
 * Open the viewer's thread with an agent focused on one of its tasks, with the task's detail
 * shown. Before the thread exists, a new chat with the agent starts it, and the shell focuses
 * that chat on the task once it's created. From the thread itself (*from*) it opens in place.
 *
 * :param agent: The agent, with its name when the caller has it.
 * :raises: When the viewer can't read the agent's thread.
 */
export async function openAgentTask(
  agent: { id: string; name?: string | null },
  task: FocusedTaskRef,
  navigate: (to: string) => void,
  from?: string | null,
): Promise<void> {
  markTaskOpened(task.ticketId);
  const { conversation_id: threadId } = await getOmniAgentThread(agent.id);
  if (!threadId) {
    focusNextAgentThread(agent.id, task);
    const name = agent.name || (await getOmniAgent(agent.id)).name;
    // Named by id too, so an agent shared with the viewer isn't a same-named one of theirs.
    navigate(`/?project=${encodeURIComponent(name)}&agent=${encodeURIComponent(agent.id)}`);
    return;
  }
  focusTask(threadId, task);
  showTaskDetail(threadId);
  openTasksTab(threadId);
  if (threadId !== from) navigate(`/c/${encodeURIComponent(threadId)}`);
}

/**
 * Where a Tasks page row goes. A task an agent has now (its receiver, once handed off) opens
 * in the viewer's thread with that agent, focused on the task with its detail in the Tasks
 * tab, so the agent's board stays internal. A project task opens on its project's page, as
 * does an agent's task when its thread can't be read or the agent's id isn't known.
 */
export async function openGlobalTask(
  task: GlobalTask,
  navigate: (to: string) => void,
  from?: string | null,
): Promise<void> {
  markTaskOpened(task.id);
  const onItsBoard = () => {
    if (task.number != null) navigate(`/projects/${task.project_id}/T-${task.number}`);
  };
  const agent = currentAgentOf(task);
  if (!agent.id) {
    onItsBoard();
    return;
  }
  try {
    await openAgentTask(
      { id: agent.id, name: agent.name ?? task.project_name },
      {
        projectId: task.project_id,
        ticketId: task.id,
        number: task.number ?? null,
        title: task.title,
      },
      navigate,
      from,
    );
  } catch {
    // An agent the viewer can't chat with, such as one shared only through its board, keeps
    // its task there; a new chat by name could open the viewer's own agent of that name.
    onItsBoard();
  }
}
