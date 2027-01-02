import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import type { GlobalTask } from "@/lib/globalTasksApi";
import {
  getOmniAgentThread,
  OMNI_AGENT_TASK_CHAT_LABEL,
  OMNI_AGENT_THREAD_LABEL,
  openOmniAgentTaskChat,
} from "@/lib/omniAgentsApi";
import { createSession, getSession, launchRunner } from "@/lib/sessionsApi";
import { useChatStore } from "@/store/chatStore";
import {
  isTaskChatLaunching,
  onTaskChatLaunched,
  resetTaskChatLaunchesForTesting,
} from "@/store/taskChatLaunches";
import {
  getFocusedTask,
  openTask,
  resetTaskFocusForTesting,
  showTaskDetail,
  takeNextAgentThreadFocus,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { useSessionTasksActions } from "@/store/sessionTasksActions";
import type * as OmniAgentsApiModule from "@/lib/omniAgentsApi";
import type * as SessionsApiModule from "@/lib/sessionsApi";
import { openGlobalTask, openTaskChat } from "./openGlobalTask";

// The thread read and the task chat's open are server calls; each test picks what exists yet.
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApiModule>()),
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
    // A chat that isn't the agent's: its id names no agent, so the thread is where a task opens.
    vi.mocked(getSession).mockResolvedValue({
      id: "other",
      projectId: "p-other",
      labels: {},
    } as never);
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

  it("opens the agent's thread with the task's detail shown, and never a task chat", async () => {
    const navigate = vi.fn();
    const shown = renderHook(() => useTaskDetailShown("thread_1"));
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/thread_1");
    expect(getFocusedTask("thread_1")).toEqual(FOCUSED);
    expect(shown.result.current).toBe(true);
    // AgentWorkspaceHost renders task details itself; never open the workflow journal Tasks tab.
    expect(useSessionTasksActions.getState().tasksTabToOpen).toBeNull();
    expect(openOmniAgentTaskChat).not.toHaveBeenCalled();
    expect(launchRunner).not.toHaveBeenCalled();
  });

  it("stays in the agent's thread it's in, with the detail shown and no navigation", async () => {
    const navigate = vi.fn();
    const shown = renderHook(() => useTaskDetailShown("thread_1"));
    await openGlobalTask(TASK, navigate, "thread_1");
    expect(navigate).not.toHaveBeenCalled();
    expect(getFocusedTask("thread_1")).toEqual(FOCUSED);
    expect(shown.result.current).toBe(true);
    expect(useSessionTasksActions.getState().tasksTabToOpen).toBeNull();
    expect(openOmniAgentTaskChat).not.toHaveBeenCalled();
  });

  it("stays in a task chat about another task of the same agent", async () => {
    vi.mocked(getSession).mockResolvedValue({
      id: "task_chat_2",
      projectId: "agent-1",
      labels: { [OMNI_AGENT_TASK_CHAT_LABEL]: "t-2" },
    } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate, "task_chat_2");
    expect(navigate).not.toHaveBeenCalled();
    expect(getFocusedTask("task_chat_2")).toEqual(FOCUSED);
  });

  it("goes to the agent's thread from a chat with some other agent", async () => {
    vi.mocked(getSession).mockResolvedValue({
      id: "other_agent_thread",
      projectId: "agent-2",
      labels: { [OMNI_AGENT_THREAD_LABEL]: "agent-2" },
    } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate, "other_agent_thread");
    expect(navigate).toHaveBeenCalledWith("/c/thread_1");
    expect(getFocusedTask("thread_1")).toEqual(FOCUSED);
  });

  it("opens a handed-off task in the thread with the agent its row names", async () => {
    const navigate = vi.fn();
    const handed = {
      ...TASK,
      agent: "Agent board",
      requester_session_id: "chat_origin_99",
      hand_off: { agent: "Tester", agent_id: "agent-2", since: 0, started: true, stalled: false },
    } as GlobalTask;
    await openGlobalTask(handed, navigate);
    expect(getOmniAgentThread).toHaveBeenCalledWith("agent-2");
    expect(navigate).toHaveBeenCalledWith("/c/thread_1");
    expect(openOmniAgentTaskChat).not.toHaveBeenCalled();
  });

  it("opens a handed-off task on its board when the receiving agent's id isn't known", async () => {
    const navigate = vi.fn();
    const handed = {
      ...TASK,
      hand_off: { agent: "Tester", since: 0, started: null, stalled: false },
    } as GlobalTask;
    await openGlobalTask(handed, navigate);
    expect(getOmniAgentThread).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith(`/projects/p-board/T-${TASK.number}`);
  });

  it.each([
    ["can't be read", new ApiError("Server error", 500, null)],
    ["is on an agent the viewer may only read", new ApiError("Forbidden", 403, null)],
  ])("opens the task on its board when the agent's thread %s", async (_case, error) => {
    vi.mocked(getOmniAgentThread).mockRejectedValue(error);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(getFocusedTask("thread_1")).toBeNull();
    expect(navigate).toHaveBeenCalledWith(`/projects/p-board/T-${TASK.number}`);
  });

  it("opens the task on its board when neither the thread nor the task can be read", async () => {
    vi.mocked(getOmniAgentThread).mockRejectedValue(NOT_FOUND);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith(`/projects/p-board/T-${TASK.number}`);
  });
});

describe("openTaskChat", () => {
  const AGENT = { id: "agent-1", name: "Agent board" };

  beforeEach(() => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue({
      id: "other",
      projectId: "p-other",
      labels: {},
    } as never);
  });
  afterEach(() => {
    resetTaskFocusForTesting();
    resetTaskChatLaunchesForTesting();
    useChatStore.setState({ queuedMessages: [] });
    window.history.replaceState(null, "", "/");
    vi.resetAllMocks();
  });

  it("starts the task's chat on its first press in one request, then its runner", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
    const navigate = vi.fn();
    await openTaskChat(AGENT, FOCUSED, navigate, "thread_1");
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

  it("brings back the task's own chat on a later press", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_1"));
    vi.mocked(getSession).mockResolvedValue({ id: "chat_1", hostId: "host-1" } as never);
    const navigate = vi.fn();
    await openTaskChat(AGENT, FOCUSED, navigate, "thread_1");
    expect(navigate).toHaveBeenCalledWith("/c/chat_1");
    expect(getFocusedTask("chat_1")).toEqual(FOCUSED);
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
    await openTaskChat(AGENT, FOCUSED, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/chat_new");
    expect(isTaskChatLaunching("chat_new")).toBe(true);
    expect(release).not.toHaveBeenCalled();
    started();
    await vi.waitFor(() => expect(isTaskChatLaunching("chat_new")).toBe(false));
    expect(release).toHaveBeenCalledWith("chat_new");
    expect(flush).toHaveBeenCalledWith("chat_new");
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
    await openTaskChat(AGENT, FOCUSED, vi.fn());
    await vi.waitFor(() => expect(refresh).toHaveBeenCalled());
    // Still held, so a send meanwhile can't reach the resume picker.
    expect(isTaskChatLaunching("chat_new")).toBe(true);
    expect(release).not.toHaveBeenCalled();
    refreshed();
    await vi.waitFor(() => expect(release).toHaveBeenCalledWith("chat_new"));
    expect(isTaskChatLaunching("chat_new")).toBe(false);
  });

  it("retries a failed launch once, then releases what was held for it", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
    vi.mocked(launchRunner).mockRejectedValue(new Error("host busy"));
    const store = useChatStore.getState();
    const release = vi.spyOn(store, "releaseHostHeldMessages").mockImplementation(() => {});
    await openTaskChat(AGENT, FOCUSED, vi.fn());
    await vi.waitFor(() => expect(isTaskChatLaunching("chat_new")).toBe(false));
    expect(launchRunner).toHaveBeenCalledTimes(2);
    expect(release).toHaveBeenCalledWith("chat_new");
  });

  it("sends what was held once a retried launch lands", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
    vi.mocked(launchRunner)
      .mockRejectedValueOnce(new Error("host busy"))
      .mockResolvedValueOnce({ runnerId: "runner_1" });
    const store = useChatStore.getState();
    const release = vi.spyOn(store, "releaseHostHeldMessages").mockImplementation(() => {});
    await openTaskChat(AGENT, FOCUSED, vi.fn());
    await vi.waitFor(() => expect(release).toHaveBeenCalledWith("chat_new"));
    expect(launchRunner).toHaveBeenCalledTimes(2);
  });

  it("holds what is sent for a new chat whose thread has no folder, then sends it", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true, null));
    const store = useChatStore.getState();
    const release = vi.spyOn(store, "releaseHostHeldMessages").mockImplementation(() => {});
    const launched = vi.spyOn(store, "markRunnerLaunched");
    vi.spyOn(store, "maybeFlushQueuedHead").mockImplementation(() => {});
    await openTaskChat(AGENT, FOCUSED, vi.fn());
    await vi.waitFor(() => expect(release).toHaveBeenCalledWith("chat_new"));
    // Nothing started: the chat's host, if any, runs it as any chat.
    expect(launchRunner).not.toHaveBeenCalled();
    expect(launched).not.toHaveBeenCalled();
  });

  it("starts a task's own chat whose launch failed on its next press", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_1"));
    vi.mocked(getSession).mockResolvedValue({
      id: "chat_1",
      hostId: null,
      runnerId: null,
    } as never);
    vi.mocked(launchRunner).mockResolvedValue({ runnerId: "runner_1" });
    const navigate = vi.fn();
    await openTaskChat(AGENT, FOCUSED, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/chat_1");
    await vi.waitFor(() =>
      expect(launchRunner).toHaveBeenCalledWith("host-1", "chat_1", "/work/agent"),
    );
  });

  it("doesn't navigate when the chat it opens is the one the viewer is in", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_1"));
    vi.mocked(getSession).mockResolvedValue({ id: "chat_1", hostId: "host-1" } as never);
    const navigate = vi.fn();
    await openTaskChat(AGENT, FOCUSED, navigate, "chat_1");
    expect(navigate).not.toHaveBeenCalled();
    expect(getFocusedTask("chat_1")).toEqual(FOCUSED);
  });

  it("opens the chat with the agent a task was handed to, by the agent's id", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_2"));
    vi.mocked(getSession).mockResolvedValue({ id: "chat_2", hostId: "host-1" } as never);
    const navigate = vi.fn();
    await openTaskChat({ id: "agent-2" }, FOCUSED, navigate);
    expect(openOmniAgentTaskChat).toHaveBeenCalledWith("agent-2", "t-1");
    expect(navigate).toHaveBeenCalledWith("/c/chat_2");
  });

  it("leaves the task for the agent's new chat when it can't have a chat and has no thread yet", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: null } as never);
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened(null, false, null));
    const navigate = vi.fn();
    await openTaskChat(AGENT, FOCUSED, navigate);
    expect(createSession).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith("/?project=Agent%20board&agent=agent-1");
    expect(takeNextAgentThreadFocus("agent-1", Date.now())).toEqual(FOCUSED);
  });

  it("starts the chat without showing its detail, and leaves the thread's detail behind on a phone", async () => {
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
    const { result } = renderHook(() => ({
      thread: useTaskDetailShown("thread_1"),
      chat: useTaskDetailShown("chat_new"),
    }));
    openTask("thread_1", FOCUSED);
    act(() => showTaskDetail("thread_1"));
    expect(result.current).toEqual({ thread: true, chat: false });
    await openTaskChat(AGENT, FOCUSED, vi.fn(), "thread_1");
    // No sheet over the new chat, and none left open in the thread the viewer went back to.
    expect(result.current).toEqual({ thread: false, chat: false });
    expect(getFocusedTask("chat_new")).toEqual(FOCUSED);
  });

  it("keeps the thread's detail open beside it on desktop", async () => {
    vi.stubGlobal("matchMedia", () => ({
      matches: true,
      addEventListener() {},
      removeEventListener() {},
    }));
    vi.mocked(openOmniAgentTaskChat).mockResolvedValue(opened("chat_new", true));
    const { result } = renderHook(() => useTaskDetailShown("thread_1"));
    openTask("thread_1", FOCUSED);
    act(() => showTaskDetail("thread_1"));
    await openTaskChat(AGENT, FOCUSED, vi.fn(), "thread_1");
    expect(result.current).toBe(true);
    vi.unstubAllGlobals();
  });

  it("rejects when the chat can't be opened, so the detail can say so", async () => {
    vi.mocked(openOmniAgentTaskChat).mockRejectedValue(new ApiError("Forbidden", 403, null));
    await expect(openTaskChat(AGENT, FOCUSED, vi.fn())).rejects.toBeInstanceOf(ApiError);
    expect(getFocusedTask("chat_new")).toBeNull();
  });

  it("routes a chat-originated task directly back to its requester_session_id", async () => {
    const navigate = vi.fn();
    await openGlobalTask(
      {
        id: "t-chat-1",
        number: null,
        project_id: "agent-1",
        project_name: "Agent board",
        title: "Initial investigation: trace checkout timeouts",
        latest_update: "Started in chat",
        stage: { id: "open", name: "Open", is_complete: false, outcome: null },
        state: "in_progress",
        lifecycle_state: "queued",
        canceled: false,
        requested_by: null,
        owner_id: null,
        agent: "Agent board",
        agent_id: "agent-1",
        target_date: null,
        created_at: 1,
        updated_at: 1,
        ask: null,
        needs_you: false,
        needs_human: null,
        mine: true,
        requester_session_id: "chat_origin_42",
      },
      navigate,
    );
    expect(navigate).toHaveBeenCalledWith("/c/chat_origin_42");
    expect(getFocusedTask("chat_origin_42")).toEqual({
      projectId: "agent-1",
      ticketId: "t-chat-1",
      number: null,
      title: "Initial investigation: trace checkout timeouts",
    });
  });
});
