import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import type { GlobalTask } from "@/lib/globalTasksApi";
import {
  claimOmniAgentTaskChat,
  getOmniAgentTaskChat,
  getOmniAgentThread,
} from "@/lib/omniAgentsApi";
import { createSession, getSession } from "@/lib/sessionsApi";
import {
  getFocusedTask,
  resetTaskFocusForTesting,
  takeNextAgentThreadFocus,
} from "@/store/taskFocus";
import { openGlobalTask } from "./openGlobalTask";

// The thread and task-chat lookups and the chat's create are server calls; each test picks
// what exists yet.
vi.mock("@/lib/omniAgentsApi", () => ({
  claimOmniAgentTaskChat: vi.fn(),
  getOmniAgent: vi.fn(),
  getOmniAgentTaskChat: vi.fn(),
  getOmniAgentThread: vi.fn(),
}));
vi.mock("@/lib/sessionsApi", () => ({ createSession: vi.fn(), getSession: vi.fn() }));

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
      hostId: "host-1",
      workspace: "/work/agent",
      terminalLaunchArgs: ["--permission-mode", "auto"],
      // The thread's own label stays on the thread.
      labels: { "omnigent.ui": "terminal", "omnigent.wrapper": "claude-native" },
      title: "Ship it",
    });
    expect(claimOmniAgentTaskChat).toHaveBeenCalledWith("agent-1", "t-1", "chat_new");
    expect(navigate).toHaveBeenCalledWith("/c/chat_new");
    expect(getFocusedTask("chat_new")).toEqual(FOCUSED);
    expect(getFocusedTask("thread_1")).toBeNull();
  });

  it("opens the chat another tab claimed first", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "thread_1" } as never);
    vi.mocked(getSession).mockResolvedValue(THREAD as never);
    vi.mocked(createSession).mockResolvedValue({ id: "chat_new" } as never);
    vi.mocked(claimOmniAgentTaskChat).mockResolvedValue({
      conversation_id: "chat_first",
      claimed: false,
    } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/chat_first");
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
