import { archiveConversation } from "@/hooks/useConversations";
import { ApiError } from "@/lib/apiError";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { UI_MODE_LABEL_KEY, WRAPPER_LABEL_KEY } from "@/lib/nativeCodingAgents";
import {
  claimOmniAgentTaskChat,
  getOmniAgent,
  getOmniAgentTaskChat,
  getOmniAgentThread,
  type OmniAgentThread,
} from "@/lib/omniAgentsApi";
import { createSession, getSession, launchRunner } from "@/lib/sessionsApi";
import { currentAgentOf } from "@/pages/globalTasks/taskAgent";
import { openTasksTab } from "@/store/sessionTasksActions";
import {
  type FocusedTaskRef,
  focusNextAgentThread,
  openTask as focusTask,
  showTaskDetail,
} from "@/store/taskFocus";
import {
  isTaskChatLaunching,
  launchTaskChat,
  NO_TASK_CHAT_RUNNER,
  TaskChatReplaced,
} from "@/store/taskChatLaunches";
import { markTaskOpened } from "@/store/taskOpened";

/**
 * Create the viewer's chat about *task*, launched as their thread with the agent is (its agent,
 * host, folder and terminal), and start claiming it. A chat another tab claimed first wins.
 *
 * :returns: The new chat, the claim's outcome (the task's chat: this one, or the one that
 *   won), and its launch for the caller to hold sends on. A host launch takes seconds and
 *   the claim a round trip, so the chat opens before either lands. The launch settles the
 *   claim first: a lost or failed one moves what was sent to the chat that won, or to
 *   *threadId*.
 */
async function startTaskChat(
  agentId: string,
  threadId: string,
  task: FocusedTaskRef,
): Promise<{ chatId: string; claimed: Promise<string>; launch: () => Promise<unknown> }> {
  const thread = await getSession(threadId);
  const labels: Record<string, string> = {};
  for (const key of [UI_MODE_LABEL_KEY, WRAPPER_LABEL_KEY]) {
    const value = thread.labels?.[key];
    if (value) labels[key] = value;
  }
  const { hostId, workspace } = thread;
  const launchOn = hostId && workspace ? { hostId, workspace } : null;
  const chat = await createSession(thread.agentId, [], {
    projectId: thread.projectId ?? agentId,
    ...(hostId && !launchOn ? { hostId } : {}),
    ...(workspace && !launchOn ? { workspace } : {}),
    ...(thread.terminalLaunchArgs?.length ? { terminalLaunchArgs: thread.terminalLaunchArgs } : {}),
    labels,
    title: task.title,
  });
  const claimed = claimOmniAgentTaskChat(agentId, task.ticketId, chat.id).then(
    // The server archives a chat that lost the claim.
    ({ conversation_id: winner }) => winner || chat.id,
    (error: unknown) => {
      // Unclaimed, nothing would ever open it again.
      void archiveConversation(chat.id, true).catch(() => {});
      throw error;
    },
  );
  return {
    chatId: chat.id,
    claimed,
    launch: async () => {
      // Only the task's chat gets a runner; a lost claim leaves nothing to start.
      const winner = await claimed.catch(() => threadId);
      if (winner !== chat.id) throw new TaskChatReplaced(winner);
      if (!launchOn) return NO_TASK_CHAT_RUNNER;
      return launchRunner(launchOn.hostId, chat.id, launchOn.workspace);
    },
  };
}

/**
 * Start *chatId*'s runner on its thread's host and folder when it has neither host nor runner,
 * as a chat whose first launch failed is left. A later open so repairs it.
 */
async function relaunchStrandedTaskChat(
  chatId: string,
  threadRead: Promise<OmniAgentThread>,
): Promise<void> {
  if (isTaskChatLaunching(chatId)) return;
  const chat = await getSession(chatId);
  if (chat.hostId || chat.runnerId) return;
  const { conversation_id: threadId } = await threadRead;
  if (!threadId) return;
  const { hostId, workspace } = await getSession(threadId);
  if (!hostId || !workspace) return;
  await launchTaskChat(chatId, () => launchRunner(hostId, chatId, workspace));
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
  // Read alongside the task's chat: a first open needs it, and waiting for one before the
  // other held the click for both round trips.
  const threadRead = Promise.resolve(getOmniAgentThread(agent.id));
  threadRead.catch(() => {});
  // Undefined when the task can't have a chat of its own, such as a ticket the viewer
  // didn't ask for: it opens in their thread with the agent instead.
  const ownChat = await getOmniAgentTaskChat(agent.id, task.ticketId).then(
    ({ conversation_id }) => conversation_id,
    (error: unknown) => {
      if (error instanceof ApiError && error.status === 404) return undefined;
      throw error;
    },
  );
  const show = (chatId: string, go = true) => {
    focusTask(chatId, task);
    showTaskDetail(chatId);
    openTasksTab(chatId);
    if (go && chatId !== from) navigate(`/c/${encodeURIComponent(chatId)}`);
  };
  if (ownChat) {
    show(ownChat);
    void relaunchStrandedTaskChat(ownChat, threadRead).catch(() => {});
    return;
  }
  const { conversation_id: threadId } = await threadRead;
  if (!threadId) {
    focusNextAgentThread(agent.id, task);
    const name = agent.name || (await getOmniAgent(agent.id)).name;
    // Named by id too, so an agent shared with the viewer isn't a same-named one of theirs.
    navigate(`/?project=${encodeURIComponent(name)}&agent=${encodeURIComponent(agent.id)}`);
    return;
  }
  const started =
    ownChat === undefined ? null : await startTaskChat(agent.id, threadId, task).catch(() => null);
  if (!started) {
    show(threadId);
    return;
  }
  show(started.chatId);
  // Held from here, so what's sent during the claim waits for it too.
  void launchTaskChat(started.chatId, started.launch);
  const settled = await started.claimed.catch(() => threadId);
  // Moved on only while the viewer is still in the chat that lost, not once they've left it.
  if (settled !== started.chatId) show(settled, viewing(started.chatId));
}

function viewing(chatId: string): boolean {
  const match = /\/c\/([^/]+)\/?$/.exec(window.location.pathname);
  return match !== null && decodeURIComponent(match[1]) === chatId;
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
