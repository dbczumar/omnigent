import { isDesktopLayout } from "@/hooks/useIsMobileViewport";
import type { GlobalTask } from "@/lib/globalTasksApi";
import {
  agentOfChat,
  getOmniAgent,
  getOmniAgentThread,
  openOmniAgentTaskChat,
  type OmniAgentTaskChatOpened,
} from "@/lib/omniAgentsApi";
import { getSession, launchRunner } from "@/lib/sessionsApi";
import type { Session } from "@/lib/types";
import { currentAgentOf } from "@/pages/globalTasks/taskAgent";
import { openTasksTab } from "@/store/sessionTasksActions";
import type { FocusedTaskRef } from "@/lib/taskFocusHint";
import {
  focusNextAgentThread,
  hideTaskDetail,
  openTask as focusTask,
  showTaskDetail,
} from "@/store/taskFocus";
import { isTaskChatLaunching, launchTaskChat, NO_TASK_CHAT_RUNNER } from "@/store/taskChatLaunches";
import { markTaskOpened } from "@/store/taskOpened";

type Launch = OmniAgentTaskChatOpened["launch"];

/** The agent a task opens with, named when the caller has its name. */
interface AgentRef {
  id: string;
  name?: string | null;
}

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
 * *from* when it's a chat with the agent, its thread or a chat about one of its tasks; else the
 * thread. Only a chat that isn't the thread itself is read, to learn which agent it's with.
 */
function chatWithAgent(
  from: string | null | undefined,
  agentId: string,
  threadId: string | null,
  fromChat: Session | null,
): string | null {
  if (!from) return threadId;
  if (from === threadId) return from;
  return fromChat && agentOfChat(fromChat.labels, fromChat.projectId) === agentId ? from : threadId;
}

/** Show *task*'s detail in *chatId*'s Tasks panel, and go to the chat unless it's *from*. */
function showInChat(
  chatId: string,
  task: FocusedTaskRef,
  navigate: (to: string) => void,
  from?: string | null,
): void {
  focusTask(chatId, task);
  showTaskDetail(chatId);
  openTasksTab(chatId);
  if (chatId !== from) navigate(`/c/${encodeURIComponent(chatId)}`);
}

/**
 * Open *task*'s detail beside the chat the viewer is in. From a chat with *agent*, the viewer
 * stays in it; from anywhere else, the agent's thread opens with the detail shown, and before
 * the viewer has a thread with the agent, a new chat with the agent starts one, focused on the
 * task once it's created. The task's own chat is reached from its detail, not from here.
 *
 * :param agent: The agent, with its name when the caller has it.
 * :raises: When the viewer can't read the agent's thread.
 */
export async function openAgentTask(
  agent: AgentRef,
  task: FocusedTaskRef,
  navigate: (to: string) => void,
  from?: string | null,
): Promise<void> {
  markTaskOpened(task.ticketId);
  // Read together: the thread and the chat the viewer is in are both needed to decide.
  const [{ conversation_id: threadId }, fromChat] = await Promise.all([
    getOmniAgentThread(agent.id),
    from ? getSession(from).catch(() => null) : Promise.resolve(null),
  ]);
  const chatId = chatWithAgent(from, agent.id, threadId, fromChat);
  if (chatId) {
    showInChat(chatId, task, navigate, from);
    return;
  }
  focusNextAgentThread(agent.id, task);
  const name = agent.name || (await getOmniAgent(agent.id)).name;
  // Named by id too, so an agent shared with the viewer isn't a same-named one of theirs.
  navigate(`/?project=${encodeURIComponent(name)}&agent=${encodeURIComponent(agent.id)}`);
}

/**
 * Start the viewer's chat about *task* with *agent*, or bring back the one there is, and go to
 * it with the task focused. Its detail's button is the way in. Without a thread with the agent
 * there's no chat to start, so the task opens as :func:`openAgentTask` opens it.
 *
 * :raises: When the chat can't be opened, such as for an agent the viewer may only read.
 */
export async function openTaskChat(
  agent: AgentRef,
  task: FocusedTaskRef,
  navigate: (to: string) => void,
  from?: string | null,
): Promise<void> {
  markTaskOpened(task.ticketId);
  const opened = await openOmniAgentTaskChat(agent.id, task.ticketId);
  const chatId = opened.conversation_id;
  if (!chatId) {
    await openAgentTask(agent, task, navigate, from);
    return;
  }
  // The chat is focused on the task, but its detail isn't shown: the chat's own Tasks panel
  // would open over it, and on a phone the sheet would cover the composer.
  focusTask(chatId, task);
  if (chatId !== from) {
    // The detail the viewer left open in the chat they're leaving would cover the new one.
    if (from && !isDesktopLayout()) hideTaskDetail(from);
    navigate(`/c/${encodeURIComponent(chatId)}`);
  }
  if (opened.created) {
    // Held from here, so what's sent before the runner is up waits for it.
    void launchTaskChat(chatId, () => startTaskChat(chatId, opened.launch));
  } else {
    void relaunchStrandedTaskChat(chatId, opened.launch).catch(() => {});
  }
}

/**
 * Where a Tasks page row goes. A task an agent has now (its receiver, once handed off) opens
 * in the viewer's thread with that agent, with its detail shown, so the agent's board stays
 * internal. A project task opens on its project's page, as does an agent's task when its
 * thread can't be read or the agent's id isn't known.
 */
export async function openGlobalTask(
  task: GlobalTask,
  navigate: (to: string) => void,
  from?: string | null,
): Promise<void> {
  markTaskOpened(task.id);
  const focused: FocusedTaskRef = {
    projectId: task.project_id,
    ticketId: task.id,
    number: task.number ?? null,
    title: task.title,
  };
  if (task.requester_session_id && !task.hand_off) {
    showInChat(task.requester_session_id, focused, navigate, from);
    return;
  }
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
      focused,
      navigate,
      from,
    );
  } catch {
    // An agent the viewer can't chat with, such as one shared only through its board, keeps
    // its task there; a new chat by name could open the viewer's own agent of that name.
    onItsBoard();
  }
}
