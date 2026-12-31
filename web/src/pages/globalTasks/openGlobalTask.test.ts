import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { getOmniAgentThread, openOmniAgentTaskChat } from "@/lib/omniAgentsApi";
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
import type * as SessionsApiModule from "@/lib/sessionsApi";
import { openGlobalTask } from "./openGlobalTask";

// The thread read and the task chat's open are server calls; each test picks what exists yet.
vi.mock("@/lib/omniAgentsApi", () => ({
  getOmniAgent: vi.fn(),
  getOmniAgentThread: vi.fn(),
  openOmniAgentTaskChat: vi.fn(),
}));
vi.mock("@/lib/sessionsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof SessionsApiModule>()),
  createSession: vi.fn(),
  getSession: vi.fn(),
  launchRunner: vi.fn(),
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

const FOCUSED = { projectId: "p-board", ticketId: "t-1", number: 7, title: "Ship it" };

const LAUNCH = { host_id: "host-1", workspace: "/work/agent" };

/** The open's reply: *chatId*, started by this open when *created*. */
function opened(chatId: string | null, created = false, launch: unknown = LAUNCH) {
  return {
    agent_id: "agent-1",
    ticket_id: "t-1",
    conversation_id: chatId,
    created,
    launch,
  } as never;
}

describe("openGlobalTask", () => {
  beforeEach(() => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
  });
  afterEach(() => {
    resetTaskFocusForTesting();
    resetTaskChatLaunchesForTesting();
    useChatStore.setState({ queuedMessages: [] });
    window.history.replaceState(null, "", "/");
    vi.resetAllMocks();
  });

  it("leaves the task for the agent's new chat when there's no thread yet", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened(null, false, null));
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

  it("starts the task's chat on its first open in one request, then its runner", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(openOmniAgentTaskChat).toHaveBeenCalledWith("agent-1", "t-1");
    // The server starts it as the thread is; nothing is read or created here first.
    expect(getSession).not.toHaveBeenCalled();
    expect(createSession).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith("/c/chat_new");
    expect(getFocusedTask("chat_new")).toEqual(FOCUSED);
    expect(getFocusedTask("thread_1")).toBeNull();
    // On the thread's host and folder, once the chat is open.
    expect(launchRunner).toHaveBeenCalledWith("host-1", "chat_new", "/work/agent");
  });

  it("brings back the task's own chat on a later open", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_1"));
    vi.mocked(getSession).mockResolvedValue({ id: "chat_1", hostId: "host-1" } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/chat_1");
    expect(getFocusedTask("chat_1")).toEqual(FOCUSED);
    expect(getFocusedTask("thread_1")).toBeNull();
    await vi.waitFor(() => expect(getSession).toHaveBeenCalledWith("chat_1"));
    expect(launchRunner).not.toHaveBeenCalled();
  });

  it("opens a first chat before its runner has started, holding what is sent until it has", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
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
    expect(isTaskChatLaunching("chat_new")).toBe(true);
    expect(release).not.toHaveBeenCalled();
    started();
    await vi.waitFor(() => expect(isTaskChatLaunching("chat_new")).toBe(false));
    expect(release).toHaveBeenCalledWith("chat_new");
    expect(flush).toHaveBeenCalledWith("chat_new");
  });

  it("doesn't wait for the thread's read to open the task's chat", async () => {
    vi.mocked(getOmniAgentThread).mockReturnValue(new Promise(() => {}) as never);
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
    vi.mocked(launchRunner).mockResolvedValue({ runnerId: "runner_1" });
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    // Still read, as opening the thread keeps the agent on.
    expect(getOmniAgentThread).toHaveBeenCalledWith("agent-1");
    expect(navigate).toHaveBeenCalledWith("/c/chat_new");
  });

  it("re-reads the open chat's session before what was held is sent", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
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
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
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
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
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

  it("holds what is sent for a new chat whose thread has no folder, then sends it", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true, null));
    const store = useChatStore.getState();
    const release = vi.spyOn(store, "releaseHostHeldMessages").mockImplementation(() => {});
    const launched = vi.spyOn(store, "markRunnerLaunched");
    vi.spyOn(store, "maybeFlushQueuedHead").mockImplementation(() => {});
    await openGlobalTask(TASK, vi.fn());
    await vi.waitFor(() => expect(release).toHaveBeenCalledWith("chat_new"));
    // Nothing started: the chat's host, if any, runs it as any chat.
    expect(launchRunner).not.toHaveBeenCalled();
    expect(launched).not.toHaveBeenCalled();
  });

  it("starts a task's own chat whose launch failed on its next open", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_1"));
    vi.mocked(getSession).mockResolvedValue({
      id: "chat_1",
      hostId: null,
      runnerId: null,
    } as never);
    vi.mocked(launchRunner).mockResolvedValue({ runnerId: "runner_1" });
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/chat_1");
    await vi.waitFor(() =>
      expect(launchRunner).toHaveBeenCalledWith("host-1", "chat_1", "/work/agent"),
    );
  });

  it("opens the task in place from its own chat", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_1"));
    vi.mocked(getSession).mockResolvedValue({ id: "chat_1", hostId: "host-1" } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate, "chat_1");
    expect(navigate).not.toHaveBeenCalled();
    expect(getFocusedTask("chat_1")).toEqual(FOCUSED);
  });

  it("opens the chat with the agent a task was handed to, the one its row names", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_2"));
    vi.mocked(getSession).mockResolvedValue({ id: "chat_2", hostId: "host-1" } as never);
    const navigate = vi.fn();
    const handed = {
      ...TASK,
      agent: "Agent board",
      hand_off: { agent: "Tester", agent_id: "agent-2", since: 0, started: true, stalled: false },
    } as GlobalTask;
    await openGlobalTask(handed, navigate);
    expect(openOmniAgentTaskChat).toHaveBeenCalledWith("agent-2", "t-1");
    expect(navigate).toHaveBeenCalledWith("/c/chat_2");
  });

  it("opens a handed-off task on its board when the receiving agent's id isn't known", async () => {
    const navigate = vi.fn();
    const handed = {
      ...TASK,
      hand_off: { agent: "Tester", since: 0, started: null, stalled: false },
    } as GlobalTask;
    await openGlobalTask(handed, navigate);
    expect(openOmniAgentTaskChat).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith(`/projects/p-board/T-${TASK.number}`);
  });

  it.each([
    ["can't have a chat of its own", NOT_FOUND],
    ["is on an agent the viewer may only read", new ApiError("Forbidden", 403, null)],
  ])("opens a task that %s in the agent's thread", async (_case, error) => {
    vi.mocked(openOmniAgentTaskChat).mockRejectedValue(error);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(createSession).not.toHaveBeenCalled();
    expect(getFocusedTask("thread_1")).toEqual(FOCUSED);
    expect(navigate).toHaveBeenCalledWith("/c/thread_1");
  });

  it("opens the task on its board when its chat fails to open for another reason", async () => {
    vi.mocked(openOmniAgentTaskChat).mockRejectedValue(new ApiError("Server error", 500, null));
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(getFocusedTask("thread_1")).toBeNull();
    expect(navigate).toHaveBeenCalledWith(`/projects/p-board/T-${TASK.number}`);
  });

  it("opens the task on its board when neither its chat nor the thread can be read", async () => {
    vi.mocked(openOmniAgentTaskChat).mockRejectedValue(NOT_FOUND);
    vi.mocked(getOmniAgentThread).mockRejectedValue(NOT_FOUND);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith(`/projects/p-board/T-${TASK.number}`);
  });
});
