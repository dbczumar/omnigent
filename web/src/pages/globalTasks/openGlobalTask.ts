import { ApiError } from "@/lib/apiError";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { UI_MODE_LABEL_KEY, WRAPPER_LABEL_KEY } from "@/lib/nativeCodingAgents";
import {
  claimOmniAgentTaskChat,
  getOmniAgent,
  getOmniAgentTaskChat,
  getOmniAgentThread,
} from "@/lib/omniAgentsApi";
import { createSession, getSession } from "@/lib/sessionsApi";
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
 * Start the viewer's chat about *task*, launched as their thread with the agent is (its agent,
 * host, folder and terminal), and claim it. A chat another tab claimed first wins.
 */
async function startTaskChat(agentId: string, threadId: string, task: FocusedTaskRef) {
  const thread = await getSession(threadId);
  const labels: Record<string, string> = {};
  for (const key of [UI_MODE_LABEL_KEY, WRAPPER_LABEL_KEY]) {
    const value = thread.labels?.[key];
    if (value) labels[key] = value;
  }
  const chat = await createSession(thread.agentId, [], {
    projectId: thread.projectId ?? agentId,
    ...(thread.hostId ? { hostId: thread.hostId } : {}),
    ...(thread.workspace ? { workspace: thread.workspace } : {}),
    ...(thread.terminalLaunchArgs?.length ? { terminalLaunchArgs: thread.terminalLaunchArgs } : {}),
    labels,
    title: task.title,
  });
  const { conversation_id: winner } = await claimOmniAgentTaskChat(agentId, task.ticketId, chat.id);
  return winner ?? chat.id;
}

/**
 * Open the viewer's own chat with an agent about one of its tasks, with the task's detail
 * shown: the first open starts it, later ones bring it back. Before the viewer has a thread
 * with the agent, a new chat with the agent starts that thread, and the shell focuses it on
 * the task once it's created. A task that can't have a chat of its own, or whose chat can't
 * start, opens in that thread. From the chat itself (*from*) it opens in place.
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
  // Undefined when the task can't have a chat of its own, such as a ticket the viewer
  // didn't ask for: it opens in their thread with the agent instead.
  const ownChat = await getOmniAgentTaskChat(agent.id, task.ticketId).then(
    ({ conversation_id }) => conversation_id,
    (error: unknown) => {
      if (error instanceof ApiError && error.status === 404) return undefined;
      throw error;
    },
  );
  let chatId = ownChat;
  if (!chatId) {
    const { conversation_id: threadId } = await getOmniAgentThread(agent.id);
    if (!threadId) {
      focusNextAgentThread(agent.id, task);
      const name = agent.name || (await getOmniAgent(agent.id)).name;
      // Named by id too, so an agent shared with the viewer isn't a same-named one of theirs.
      navigate(`/?project=${encodeURIComponent(name)}&agent=${encodeURIComponent(agent.id)}`);
      return;
    }
    chatId =
      ownChat === undefined
        ? threadId
        : await startTaskChat(agent.id, threadId, task).catch(() => threadId);
  }
  focusTask(chatId, task);
  showTaskDetail(chatId);
  openTasksTab(chatId);
  if (chatId !== from) navigate(`/c/${encodeURIComponent(chatId)}`);
}

/**
 * Where a Tasks page row goes. A task an agent has now (its receiver, once handed off) opens
 * in the viewer's chat with that agent about it, with its detail in the Tasks tab, so the agent's board stays internal. A project task opens on its project's page, as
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
