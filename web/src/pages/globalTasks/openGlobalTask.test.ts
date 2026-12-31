import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import type { GlobalTask } from "@/lib/globalTasksApi";
import {
  claimOmniAgentTaskChat,
  getOmniAgentTaskChat,
  getOmniAgentThread,
} from "@/lib/omniAgentsApi";
import { archiveConversation } from "@/hooks/useConversations";
import { createSession, getSession, launchRunner } from "@/lib/sessionsApi";
import { useChatStore } from "@/store/chatStore";
import {
  isTaskChatLaunching,
  onTaskChatLaunched,
  resetTaskChatLaunchesForTesting,
} from "@/store/taskChatLaunches";
import {
  getFocusedTask,
  resetTaskFocusForTesting,
  takeNextAgentThreadFocus,
} from "@/store/taskFocus";
import type * as ConversationsModule from "@/hooks/useConversations";
import type * as SessionsApiModule from "@/lib/sessionsApi";
import { openGlobalTask } from "./openGlobalTask";

// The thread and task-chat lookups and the chat's create are server calls; each test picks
// what exists yet.
vi.mock("@/lib/omniAgentsApi", () => ({
  claimOmniAgentTaskChat: vi.fn(),
  getOmniAgent: vi.fn(),
  getOmniAgentTaskChat: vi.fn(),
  getOmniAgentThread: vi.fn(),
}));
vi.mock("@/lib/sessionsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof SessionsApiModule>()),
  createSession: vi.fn(),
  getSession: vi.fn(),
  launchRunner: vi.fn(),
}));
vi.mock("@/hooks/useConversations", async (importOriginal) => ({
  ...(await importOriginal<typeof ConversationsModule>()),
  archiveConversation: vi.fn(),
}));

const TASK = {
  id: "t-1",
  project_id: "p-board",
  project_name: "Agent board",
  agent_id: "agent-1",
  number: 7,
  title: "Ship it",
} as GlobalTask;

const NOT_FOUND = new ApiError("Not found", 404, null);

/** A navigate that moves the page, as the app's router does before it renders. */
function followingNavigate() {
  return vi.fn((to: string) => {
    window.history.pushState(null, "", to);
  });
}
const FOCUSED = { projectId: "p-board", ticketId: "t-1", number: 7, title: "Ship it" };

const THREAD = {
  id: "thread_1",
  agentId: "claude-native",
  projectId: "p-board",
  hostId: "host-1",
  workspace: "/work/agent",
  terminalLaunchArgs: ["--permission-mode", "auto"],
  labels: {
    "omnigent.ui": "terminal",
    "omnigent.wrapper": "claude-native",
    omni_agent_thread: "agent-1",
  },
};

describe("openGlobalTask", () => {
  beforeEach(() => {
    vi.mocked(getOmniAgentTaskChat).mockResolvedValue({ conversation_id: null } as never);
  });
  afterEach(() => {
    resetTaskFocusForTesting();
    resetTaskChatLaunchesForTesting();
    useChatStore.setState({ queuedMessages: [] });
    window.history.replaceState(null, "", "/");
    vi.resetAllMocks();
  });

  it("leaves the task for the agent's new chat when there's no thread yet", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: null } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/?project=Agent%20board&agent=agent-1");
    expect(createSession).not.toHaveBeenCalled();
    // A thread from before the click isn't the new one, so the focus stays for that one.
    expect(takeNextAgentThreadFocus("agent-1", Date.now() - 3600 * 1000)).toBeNull();
    expect(takeNextAgentThreadFocus("agent-1", Date.now())).toEqual(FOCUSED);
    // It's taken once, so a later thread with the agent opens unfocused.
    expect(takeNextAgentThreadFocus("agent-1", Date.now())).toBeNull();
  });

  it("brings back the task's own chat on a later open", async () => {
    vi.mocked(getOmniAgentTaskChat).mockResolvedValue({ conversation_id: "chat_1" } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(getOmniAgentTaskChat).toHaveBeenCalledWith("agent-1", "t-1");
    expect(createSession).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith("/c/chat_1");
    expect(getFocusedTask("chat_1")).toEqual(FOCUSED);
    expect(getFocusedTask("thread_1")).toBeNull();
  });

  it("starts the task's chat on its first open, launched as the agent's thread is", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    vi.mocked(claimOmniAgentTaskChat).mockResolvedValue({ conversation_id: "chat_new" } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(createSession).toHaveBeenCalledWith("claude-native", [], {
      projectId: "p-board",
      terminalLaunchArgs: ["--permission-mode", "auto"],
      // The thread's own label stays on the thread.
      labels: { "omnigent.ui": "terminal", "omnigent.wrapper": "claude-native" },
      title: "Ship it",
    });
    expect(claimOmniAgentTaskChat).toHaveBeenCalledWith("agent-1", "t-1", "chat_new");
    expect(navigate).toHaveBeenCalledWith("/c/chat_new");
    expect(getFocusedTask("chat_new")).toEqual(FOCUSED);
    expect(getFocusedTask("thread_1")).toBeNull();
    // On the thread's host and folder, once the chat is open.
    expect(launchRunner).toHaveBeenCalledWith("host-1", "chat_new", "/work/agent");
  });

  it("opens a first chat before its runner has started, holding what is sent until it has", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    vi.mocked(claimOmniAgentTaskChat).mockResolvedValue({ conversation_id: "chat_new" } as never);
    let started!: () => void;
    vi.mocked(launchRunner).mockReturnValue(
      new Promise((resolve) => {
        started = () => resolve({ runnerId: "runner_1" });
      }),
    );
    const store = useChatStore.getState();
    const release = vi.spyOn(store, "releaseHostHeldMessages").mockImplementation(() => {});
    const flush = vi.spyOn(store, "maybeFlushQueuedHead").mockImplementation(() => {});
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/chat_new");
    expect(getFocusedTask("chat_new")).toEqual(FOCUSED);
    expect(isTaskChatLaunching("chat_new")).toBe(true);
    expect(release).not.toHaveBeenCalled();
    started();
    await vi.waitFor(() => expect(isTaskChatLaunching("chat_new")).toBe(false));
    expect(release).toHaveBeenCalledWith("chat_new");
    expect(flush).toHaveBeenCalledWith("chat_new");
  });

  it("opens a first chat before its claim lands, reading the thread alongside the task's chat", async () => {
    let found!: (value: unknown) => void;
    vi.mocked(getOmniAgentTaskChat).mockReturnValue(
      new Promise((resolve) => {
        found = resolve;
      }) as never,
    );
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    let claim!: (value: unknown) => void;
    vi.mocked(claimOmniAgentTaskChat).mockReturnValue(
      new Promise((resolve) => {
        claim = resolve;
      }) as never,
    );
    vi.mocked(launchRunner).mockResolvedValue({ runnerId: "runner_1" });
    const navigate = vi.fn();
    const opened = openGlobalTask(TASK, navigate);
    // The thread is read while the task's chat is still being looked up.
    expect(getOmniAgentThread).toHaveBeenCalledWith("agent-1");
    found({ conversation_id: null });
    await vi.waitFor(() => expect(navigate).toHaveBeenCalledWith("/c/chat_new"));
    // What is sent before the claim lands is held for the runner.
    expect(isTaskChatLaunching("chat_new")).toBe(true);
    expect(launchRunner).not.toHaveBeenCalled();
    claim({ conversation_id: "chat_new", claimed: true });
    await opened;
    await vi.waitFor(() =>
      expect(launchRunner).toHaveBeenCalledWith("host-1", "chat_new", "/work/agent"),
    );
    expect(navigate).toHaveBeenCalledTimes(1);
  });

  it("re-reads the open chat's session before what was held is sent", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    vi.mocked(claimOmniAgentTaskChat).mockResolvedValue({ conversation_id: "chat_new" } as never);
    vi.mocked(launchRunner).mockResolvedValue({ runnerId: "runner_1" });
    let refreshed!: () => void;
    const refresh = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          refreshed = resolve;
        }),
    );
    onTaskChatLaunched("chat_new", refresh);
    const store = useChatStore.getState();
    const release = vi.spyOn(store, "releaseHostHeldMessages").mockImplementation(() => {});
    await openGlobalTask(TASK, vi.fn());
    await vi.waitFor(() => expect(refresh).toHaveBeenCalled());
    // Still held, so a send meanwhile can't reach the resume picker.
    expect(isTaskChatLaunching("chat_new")).toBe(true);
    expect(release).not.toHaveBeenCalled();
    refreshed();
    await vi.waitFor(() => expect(release).toHaveBeenCalledWith("chat_new"));
    expect(isTaskChatLaunching("chat_new")).toBe(false);
  });

  it("retries a failed launch once, then fails what was held for it", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    vi.mocked(claimOmniAgentTaskChat).mockResolvedValue({ conversation_id: "chat_new" } as never);
    vi.mocked(launchRunner).mockRejectedValue(new Error("host busy"));
    const store = useChatStore.getState();
    const release = vi.spyOn(store, "releaseHostHeldMessages").mockImplementation(() => {});
    const fail = vi.spyOn(store, "failHostHeldMessages").mockImplementation(() => {});
    await openGlobalTask(TASK, vi.fn());
    await vi.waitFor(() => expect(isTaskChatLaunching("chat_new")).toBe(false));
    expect(launchRunner).toHaveBeenCalledTimes(2);
    expect(fail).toHaveBeenCalledWith("chat_new", expect.any(String));
    expect(release).not.toHaveBeenCalled();
  });

  it("sends what was held once a retried launch lands", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    vi.mocked(claimOmniAgentTaskChat).mockResolvedValue({ conversation_id: "chat_new" } as never);
    vi.mocked(launchRunner)
      .mockRejectedValueOnce(new Error("host busy"))
      .mockResolvedValueOnce({ runnerId: "runner_1" });
    const store = useChatStore.getState();
    const release = vi.spyOn(store, "releaseHostHeldMessages").mockImplementation(() => {});
    const fail = vi.spyOn(store, "failHostHeldMessages").mockImplementation(() => {});
    await openGlobalTask(TASK, vi.fn());
    await vi.waitFor(() => expect(release).toHaveBeenCalledWith("chat_new"));
    expect(launchRunner).toHaveBeenCalledTimes(2);
    expect(fail).not.toHaveBeenCalled();
  });

  it("starts a task's own chat whose launch failed on its next open", async () => {
    vi.mocked(getOmniAgentTaskChat).mockResolvedValue({ conversation_id: "chat_1" } as never);
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockImplementation(async (id: string) =>
      id === "chat_1" ? ({ id, hostId: null, runnerId: null } as never) : (THREAD as never),
    );
    vi.mocked(launchRunner).mockResolvedValue({ runnerId: "runner_1" });
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/chat_1");
    expect(createSession).not.toHaveBeenCalled();
    await vi.waitFor(() =>
      expect(launchRunner).toHaveBeenCalledWith("host-1", "chat_1", "/work/agent"),
    );
  });

  it("leaves a task's own chat that has its host as it is", async () => {
    vi.mocked(getOmniAgentTaskChat).mockResolvedValue({ conversation_id: "chat_1" } as never);
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockImplementation(async (id: string) =>
      id === "chat_1" ? ({ id, hostId: "host-1", runnerId: null } as never) : (THREAD as never),
    );
    await openGlobalTask(TASK, vi.fn());
    await vi.waitFor(() => expect(getSession).toHaveBeenCalledWith("chat_1"));
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });
    expect(getSession).not.toHaveBeenCalledWith("thread_1");
    expect(launchRunner).not.toHaveBeenCalled();
  });

  it("archives a started chat whose claim fails, and opens the thread", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    vi.mocked(claimOmniAgentTaskChat).mockRejectedValue(new Error("offline"));
    vi.mocked(archiveConversation).mockResolvedValue({} as never);
    const navigate = followingNavigate();
    await openGlobalTask(TASK, navigate);
    expect(archiveConversation).toHaveBeenCalledWith("chat_new", true);
    expect(launchRunner).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenLastCalledWith("/c/thread_1");
  });

  it("opens the chat another tab claimed first", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    vi.mocked(claimOmniAgentTaskChat).mockResolvedValue({
      conversation_id: "chat_first",
      claimed: false,
    } as never);
    const navigate = followingNavigate();
    await openGlobalTask(TASK, navigate);
    // The new chat opened at once, then gave way to the one that won.
    expect(navigate).toHaveBeenLastCalledWith("/c/chat_first");
    expect(getFocusedTask("chat_first")).toEqual(FOCUSED);
    // The losing chat is the server's to archive, and never starts.
    expect(launchRunner).not.toHaveBeenCalled();
  });

  it("moves what was sent during a lost claim to the chat that won", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    let claim!: (value: unknown) => void;
    vi.mocked(claimOmniAgentTaskChat).mockReturnValue(
      new Promise((resolve) => {
        claim = resolve;
      }) as never,
    );
    const store = useChatStore.getState();
    const flush = vi.spyOn(store, "maybeFlushQueuedHead").mockImplementation(() => {});
    const fail = vi.spyOn(store, "failHostHeldMessages");
    const navigate = followingNavigate();
    const opened = openGlobalTask(TASK, navigate);
    await vi.waitFor(() => expect(navigate).toHaveBeenCalledWith("/c/chat_new"));
    useChatStore.setState({
      queuedMessages: [
        { queueId: "q_early", text: "early", conversationId: "chat_new", waitingForHost: true },
      ],
    });
    claim({ conversation_id: "chat_first", claimed: false });
    await opened;
    await vi.waitFor(() => expect(isTaskChatLaunching("chat_new")).toBe(false));
    const [moved] = useChatStore.getState().queuedMessages;
    expect(moved).toMatchObject({ text: "early", conversationId: "chat_first" });
    expect(moved.waitingForHost).toBeFalsy();
    // Left to the winner's own drain, which waits for its host.
    expect(flush).not.toHaveBeenCalled();
    // A lost claim is no host failure: nothing is retried or failed.
    expect(fail).not.toHaveBeenCalled();
    expect(launchRunner).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenLastCalledWith("/c/chat_first");
  });

  it("moves what was sent during a failed claim to the thread", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    let refuse!: (error: unknown) => void;
    vi.mocked(claimOmniAgentTaskChat).mockReturnValue(
      new Promise((_resolve, reject) => {
        refuse = reject;
      }) as never,
    );
    vi.mocked(archiveConversation).mockResolvedValue({} as never);
    const store = useChatStore.getState();
    vi.spyOn(store, "maybeFlushQueuedHead").mockImplementation(() => {});
    const navigate = followingNavigate();
    const opened = openGlobalTask(TASK, navigate);
    await vi.waitFor(() => expect(navigate).toHaveBeenCalledWith("/c/chat_new"));
    useChatStore.setState({
      queuedMessages: [
        { queueId: "q_early", text: "early", conversationId: "chat_new", waitingForHost: true },
      ],
    });
    refuse(new Error("offline"));
    await opened;
    await vi.waitFor(() => expect(isTaskChatLaunching("chat_new")).toBe(false));
    expect(useChatStore.getState().queuedMessages).toMatchObject([
      { text: "early", conversationId: "thread_1" },
    ]);
    expect(navigate).toHaveBeenLastCalledWith("/c/thread_1");
  });

  it("holds what is sent during the claim for a thread with no folder, then sends it", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue({ ...THREAD, workspace: null } as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    let claim!: (value: unknown) => void;
    vi.mocked(claimOmniAgentTaskChat).mockReturnValue(
      new Promise((resolve) => {
        claim = resolve;
      }) as never,
    );
    const store = useChatStore.getState();
    const release = vi.spyOn(store, "releaseHostHeldMessages").mockImplementation(() => {});
    const launched = vi.spyOn(store, "markRunnerLaunched");
    vi.spyOn(store, "maybeFlushQueuedHead").mockImplementation(() => {});
    const opened = openGlobalTask(TASK, followingNavigate());
    await vi.waitFor(() => expect(isTaskChatLaunching("chat_new")).toBe(true));
    claim({ conversation_id: "chat_new", claimed: true });
    await opened;
    await vi.waitFor(() => expect(isTaskChatLaunching("chat_new")).toBe(false));
    expect(release).toHaveBeenCalledWith("chat_new");
    // Nothing started: the chat's host, if any, runs it as any chat.
    expect(launchRunner).not.toHaveBeenCalled();
    expect(launched).not.toHaveBeenCalled();
  });

  it("leaves a viewer who moved on before a lost claim landed where they are", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    let claim!: (value: unknown) => void;
    vi.mocked(claimOmniAgentTaskChat).mockReturnValue(
      new Promise((resolve) => {
        claim = resolve;
      }) as never,
    );
    const navigate = followingNavigate();
    const opened = openGlobalTask(TASK, navigate);
    await vi.waitFor(() => expect(navigate).toHaveBeenCalledWith("/c/chat_new"));
    window.history.pushState(null, "", "/c/elsewhere");
    claim({ conversation_id: "chat_first", claimed: false });
    await opened;
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(window.location.pathname).toBe("/c/elsewhere");
    expect(getFocusedTask("chat_first")).toEqual(FOCUSED);
  });

  it("opens the chat with the agent a task was handed to, the one its row names", async () => {
    vi.mocked(getOmniAgentTaskChat).mockResolvedValue({ conversation_id: "chat_2" } as never);
    const navigate = vi.fn();
    const handed = {
      ...TASK,
      agent: "Agent board",
      hand_off: { agent: "Tester", agent_id: "agent-2", since: 0, started: true, stalled: false },
    } as GlobalTask;
    await openGlobalTask(handed, navigate);
    expect(getOmniAgentTaskChat).toHaveBeenCalledWith("agent-2", "t-1");
    expect(navigate).toHaveBeenCalledWith("/c/chat_2");
  });

  it("opens a handed-off task on its board when the receiving agent's id isn't known", async () => {
    const navigate = vi.fn();
    const handed = {
      ...TASK,
      hand_off: { agent: "Tester", since: 0, started: null, stalled: false },
    } as GlobalTask;
    await openGlobalTask(handed, navigate);
    expect(getOmniAgentTaskChat).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith(`/projects/p-board/T-${TASK.number}`);
  });

  it("opens a task that can't have a chat of its own in the agent's thread", async () => {
    vi.mocked(getOmniAgentTaskChat).mockRejectedValue(NOT_FOUND);
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(createSession).not.toHaveBeenCalled();
    expect(getFocusedTask("thread_1")).toEqual(FOCUSED);
    expect(navigate).toHaveBeenCalledWith("/c/thread_1");
  });

  it("opens the task in the agent's thread when its chat can't start", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockRejectedValue(new Error("no host"));
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(claimOmniAgentTaskChat).not.toHaveBeenCalled();
    expect(getFocusedTask("thread_1")).toEqual(FOCUSED);
    expect(navigate).toHaveBeenCalledWith("/c/thread_1");
  });

  it("opens the task on its board when reading its chat fails for another reason", async () => {
    vi.mocked(getOmniAgentTaskChat).mockRejectedValue(new ApiError("Server error", 500, null));
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(getFocusedTask("thread_1")).toBeNull();
    expect(navigate).toHaveBeenCalledWith(`/projects/p-board/T-${TASK.number}`);
  });

  it("opens the task on its board when neither its chat nor the thread can be read", async () => {
    vi.mocked(getOmniAgentTaskChat).mockRejectedValue(NOT_FOUND);
    vi.mocked(getOmniAgentThread).mockRejectedValue(NOT_FOUND);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith(`/projects/p-board/T-${TASK.number}`);
  });
});
