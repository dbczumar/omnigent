import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlobalTask } from "@/lib/globalTasksApi";
import { getOmniAgentThread } from "@/lib/omniAgentsApi";
import {
  getFocusedTask,
  resetTaskFocusForTesting,
  takeNextAgentThreadFocus,
} from "@/store/taskFocus";
import { openGlobalTask } from "./openGlobalTask";

// The thread lookup is a server call; each test picks whether the thread exists yet.
vi.mock("@/lib/omniAgentsApi", () => ({ getOmniAgentThread: vi.fn() }));

const TASK = {
  id: "t-1",
  project_id: "p-board",
  project_name: "Agent board",
  agent_id: "agent-1",
  number: 7,
  title: "Ship it",
} as GlobalTask;

const FOCUSED = { projectId: "p-board", ticketId: "t-1", number: 7, title: "Ship it" };

describe("openGlobalTask", () => {
  afterEach(() => {
    resetTaskFocusForTesting();
    vi.mocked(getOmniAgentThread).mockReset();
  });

  it("leaves the task for the agent's new chat when there's no thread yet", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: null } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/?project=Agent%20board&agent=agent-1");
    // A thread from before the click isn't the new one, so the focus stays for that one.
    expect(takeNextAgentThreadFocus("agent-1", Date.now() - 3600 * 1000)).toBeNull();
    expect(takeNextAgentThreadFocus("agent-1", Date.now())).toEqual(FOCUSED);
    // It's taken once, so a later thread with the agent opens unfocused.
    expect(takeNextAgentThreadFocus("agent-1", Date.now())).toBeNull();
  });

  it("opens the chat of the agent a task was handed to, the one its row names", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "conv_2" } as never);
    const navigate = vi.fn();
    const handed = {
      ...TASK,
      agent: "Agent board",
      hand_off: { agent: "Tester", agent_id: "agent-2", since: 0, started: true, stalled: false },
    } as GlobalTask;
    await openGlobalTask(handed, navigate);
    expect(vi.mocked(getOmniAgentThread)).toHaveBeenCalledWith("agent-2");
    expect(navigate).toHaveBeenCalledWith("/c/conv_2");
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

  it("focuses the existing thread directly", async () => {
    vi.mocked(getOmniAgentThread).mockResolvedValue({ conversation_id: "conv_1" } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/conv_1");
    expect(getFocusedTask("conv_1")).toEqual(FOCUSED);
    expect(takeNextAgentThreadFocus("agent-1", Date.now())).toBeNull();
  });
});
