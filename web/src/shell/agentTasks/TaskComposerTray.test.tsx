import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type * as OmniAgentsApi from "@/lib/omniAgentsApi";
import {
  type OmniAgent,
  OMNI_AGENT_TASK_CHAT_LABEL,
  OMNI_AGENT_THREAD_LABEL,
  OMNI_AGENTS_QUERY_KEY,
} from "@/lib/omniAgentsApi";
import {
  getFocusedTask,
  hostTaskDetailInPanel,
  openTask,
  resetTaskFocusForTesting,
  showTaskDetail,
} from "@/store/taskFocus";
import { TaskComposerTray } from "./TaskComposerTray";

vi.mock("./TaskDetail", () => ({
  TaskDetail: ({ ticketId }: { ticketId: string }) => <div>Detail of {ticketId}</div>,
}));

// The back button reads the agent's thread id from the server; the test stubs only that call.
const threadRead = vi.hoisted(() => vi.fn());
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApi>()),
  getOmniAgentThread: threadRead,
}));

const TASK = { projectId: "p-agent", ticketId: "t-7", number: 7, title: "Ship the export" };

afterEach(() => {
  resetTaskFocusForTesting();
  vi.unstubAllGlobals();
});

const AGENT = { id: "p-agent", name: "Atlas" } as OmniAgent;

function LocationProbe() {
  return <div data-testid="location">{useLocation().pathname}</div>;
}

function renderTray(labels: Record<string, string>, agents: OmniAgent[] = []) {
  const client = new QueryClient();
  client.setQueryData(["session", "conv_1"], { id: "conv_1", projectId: "p-agent", labels });
  client.setQueryData(OMNI_AGENTS_QUERY_KEY, agents);
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/c/conv_1"]}>
        <TaskComposerTray conversationId="conv_1" />
        <LocationProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("TaskComposerTray", () => {
  it("says what the chat is about, and × ends the focus", () => {
    openTask("conv_1", TASK);
    renderTray({ [OMNI_AGENT_THREAD_LABEL]: "p-agent" });
    const tray = screen.getByTestId("composer-task-tray");
    // The header names the task by its title, never its board number.
    expect(tray).toHaveTextContent("Chatting aboutShip the export");
    expect(tray).not.toHaveTextContent(/T-7/);
    fireEvent.click(screen.getByRole("button", { name: "Stop chatting about this task" }));
    expect(getFocusedTask("conv_1")).toBeNull();
    expect(screen.queryByTestId("composer-task-tray")).toBeNull();
  });

  it("keeps a chat about one task on it: it focuses there on opening, with no ×", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ id: "t-7", number: 7, title: "Ship the export" })),
    );
    renderTray({ [OMNI_AGENT_TASK_CHAT_LABEL]: "t-7" });
    const tray = await screen.findByTestId("composer-task-tray");
    expect(tray).toHaveTextContent("Chatting aboutShip the export");
    await waitFor(() => expect(getFocusedTask("conv_1")).toEqual(TASK));
    expect(screen.queryByRole("button", { name: "Stop chatting about this task" })).toBeNull();
  });

  it("shows the task's detail over the chat on a phone, where no Tasks tab hosts it", () => {
    openTask("conv_1", TASK);
    renderTray({ [OMNI_AGENT_THREAD_LABEL]: "p-agent" });
    expect(screen.queryByText("Detail of t-7")).toBeNull();
    fireEvent.click(screen.getByTestId("composer-task-tray-open"));
    expect(screen.getByText("Detail of t-7")).toBeVisible();
  });

  it("shows a detail opened elsewhere over the chat when no Tasks tab hosts it", () => {
    openTask("conv_1", TASK);
    renderTray({});
    act(() => showTaskDetail("conv_1"));
    expect(screen.getByText("Detail of t-7")).toBeVisible();
  });

  it("leaves the detail to a Tasks panel mounted beside the chat, so it shows once", () => {
    openTask("conv_1", TASK);
    renderTray({});
    const release = hostTaskDetailInPanel("conv_1");
    act(() => showTaskDetail("conv_1"));
    expect(screen.queryByText("Detail of t-7")).toBeNull();
    act(release);
    expect(screen.queryByText("Detail of t-7")).toBeVisible();
  });

  it("leaves the detail to the desktop rail's agent Tasks tab", () => {
    vi.stubGlobal(
      "matchMedia",
      vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    );
    openTask("conv_1", TASK);
    renderTray({ [OMNI_AGENT_THREAD_LABEL]: "p-agent" });
    fireEvent.click(screen.getByTestId("composer-task-tray-open"));
    expect(screen.queryByText("Detail of t-7")).toBeNull();
  });

  it("goes back to the agent's main thread from a chat about the task, which stays open", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ id: "t-7", number: 7, title: "Ship the export" })),
    );
    threadRead.mockResolvedValue({ conversation_id: "conv_thread" });
    renderTray({ [OMNI_AGENT_TASK_CHAT_LABEL]: "t-7" }, [AGENT]);
    fireEvent.click(await screen.findByRole("button", { name: "← Back to Atlas" }));
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/c/conv_thread"));
    expect(threadRead).toHaveBeenCalledWith("p-agent", { peek: true });
    // Going back doesn't end the chat's focus on the task.
    expect(getFocusedTask("conv_1")).toEqual(TASK);
  });
});
