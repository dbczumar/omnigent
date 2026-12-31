import { ApiError } from "@/lib/apiError";
import type { GlobalTask } from "@/lib/globalTasksApi";
import {
  getOmniAgent,
  getOmniAgentThread,
  openOmniAgentTaskChat,
  type OmniAgentTaskChatOpened,
} from "@/lib/omniAgentsApi";
import { getSession, launchRunner } from "@/lib/sessionsApi";
import { currentAgentOf } from "@/pages/globalTasks/taskAgent";
import { openTasksTab } from "@/store/sessionTasksActions";
import {
  type FocusedTaskRef,
  focusNextAgentThread,
  openTask as focusTask,
  showTaskDetail,
} from "@/store/taskFocus";
import { isTaskChatLaunching, launchTaskChat, NO_TASK_CHAT_RUNNER } from "@/store/taskChatLaunches";
import { markTaskOpened } from "@/store/taskOpened";

type Launch = OmniAgentTaskChatOpened["launch"];

/** Start *chatId*'s runner on its thread's host and folder (*launch*), or none without one. */
function startTaskChat(chatId: string, launch: Launch): Promise<unknown> {
  return launch
    ? launchRunner(launch.host_id, chatId, launch.workspace)
    : Promise.resolve(NO_TASK_CHAT_RUNNER);
}

/**
 * Start *chatId*'s runner on its thread's host and folder when it has neither host nor runner,
 * as a chat whose first launch failed is left. A later open so repairs it.
 */
async function relaunchStrandedTaskChat(chatId: string, launch: Launch): Promise<void> {
  if (!launch || isTaskChatLaunching(chatId)) return;
  const chat = await getSession(chatId);
  if (chat.hostId || chat.runnerId) return;
  await launchTaskChat(chatId, () => startTaskChat(chatId, launch));
}

/**
 * Open the viewer's own chat with an agent about one of its tasks, with the task's detail
 * shown: the first open starts it, later ones bring it back. Before the viewer has a thread
 * with the agent, a new chat with the agent starts that thread, and the shell focuses it on
 * the task once it's created. A task that can't have a chat of its own opens in that thread.
 * From the chat itself (*from*) it opens in place.
 *
 * :param agent: The agent, with its name when the caller has it.
 * :raises: When the viewer can't read the agent's thread, or the task's chat fails to open
 *   for another reason than its being out of their reach.
 */
export async function openAgentTask(
  agent: { id: string; name?: string | null },
  task: FocusedTaskRef,
  navigate: (to: string) => void,
  from?: string | null,
): Promise<void> {
  markTaskOpened(task.ticketId);
  // Read alongside, as opening the thread keeps the agent on; only a chat-less open waits.
  const threadRead = Promise.resolve(getOmniAgentThread(agent.id));
  threadRead.catch(() => {});
  // Undefined when the task can't have a chat of its own, such as a ticket the viewer
  // didn't ask for or an agent they may only read: it opens in their thread instead.
  const opened = await openOmniAgentTaskChat(agent.id, task.ticketId).then(
    (reply) => reply,
    (error: unknown) => {
      if (error instanceof ApiError && (error.status === 404 || error.status === 403)) {
        return undefined;
      }
      throw error;
    },
  );
  const show = (chatId: string) => {
    focusTask(chatId, task);
    showTaskDetail(chatId);
    openTasksTab(chatId);
    if (chatId !== from) navigate(`/c/${encodeURIComponent(chatId)}`);
  };
  const chatId = opened?.conversation_id;
  if (opened && chatId) {
    show(chatId);
    if (opened.created) {
      // Held from here, so what's sent before the runner is up waits for it.
      void launchTaskChat(chatId, () => startTaskChat(chatId, opened.launch));
    } else {
      void relaunchStrandedTaskChat(chatId, opened.launch).catch(() => {});
    }
    return;
  }
  const { conversation_id: threadId } = await threadRead;
  if (threadId) {
    show(threadId);
    return;
  }
  focusNextAgentThread(agent.id, task);
  const name = agent.name || (await getOmniAgent(agent.id)).name;
  // Named by id too, so an agent shared with the viewer isn't a same-named one of theirs.
  navigate(`/?project=${encodeURIComponent(name)}&agent=${encodeURIComponent(agent.id)}`);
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
