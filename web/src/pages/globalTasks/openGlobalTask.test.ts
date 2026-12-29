import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlobalTask } from "@/lib/globalTasksApi";
import type * as OmniAgentsApi from "@/lib/omniAgentsApi";
import { getOmniAgent, getOmniAgentTaskChat } from "@/lib/omniAgentsApi";
import { getFocusedTask, resetTaskFocusForTesting } from "@/store/taskFocus";
import { openAgentTaskChat, openGlobalTask } from "./openGlobalTask";

// The task chat lookup is a server call; each test picks whether the chat exists yet.
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApi>()),
  getOmniAgentTaskChat: vi.fn(),
  getOmniAgent: vi.fn(),
}));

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
    vi.mocked(getOmniAgentTaskChat).mockReset();
    vi.mocked(getOmniAgent).mockReset();
  });

  it("starts the task's own chat the first time it's opened", async () => {
    vi.mocked(getOmniAgentTaskChat).mockResolvedValue({ conversation_id: null } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(getOmniAgentTaskChat).toHaveBeenCalledWith("agent-1", "t-1");
    expect(navigate).toHaveBeenCalledWith("/?project=Agent%20board&agent=agent-1&task-chat=t-1");
  });

  it("brings back the task's chat, on the task", async () => {
    vi.mocked(getOmniAgentTaskChat).mockResolvedValue({ conversation_id: "conv_1" } as never);
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/c/conv_1");
    expect(getFocusedTask("conv_1")).toEqual(FOCUSED);
  });

  it("keeps a task it can't chat about on its board", async () => {
    vi.mocked(getOmniAgentTaskChat).mockRejectedValue(new Error("Not found"));
    const navigate = vi.fn();
    await openGlobalTask(TASK, navigate);
    expect(navigate).toHaveBeenCalledWith("/projects/p-board/T-7");
  });
});

describe("openAgentTaskChat", () => {
  afterEach(() => {
    resetTaskFocusForTesting();
    vi.mocked(getOmniAgentTaskChat).mockReset();
    vi.mocked(getOmniAgent).mockReset();
  });

  it("stays put when opened from the task's own chat", async () => {
    vi.mocked(getOmniAgentTaskChat).mockResolvedValue({ conversation_id: "conv_1" } as never);
    const navigate = vi.fn();
    await openAgentTaskChat({ id: "agent-1" }, FOCUSED, navigate, "conv_1");
    expect(navigate).not.toHaveBeenCalled();
    expect(getFocusedTask("conv_1")).toEqual(FOCUSED);
  });

  it("reads the agent's name for a new chat when the caller hasn't it", async () => {
    vi.mocked(getOmniAgentTaskChat).mockResolvedValue({ conversation_id: null } as never);
    vi.mocked(getOmniAgent).mockResolvedValue({ id: "agent-1", name: "Omni" } as never);
    const navigate = vi.fn();
    await openAgentTaskChat({ id: "agent-1" }, FOCUSED, navigate, "thread_1");
    expect(navigate).toHaveBeenCalledWith("/?project=Omni&agent=agent-1&task-chat=t-1");
  });
});
