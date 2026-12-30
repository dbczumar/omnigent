import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { getTicket } from "@/lib/factoryApi";
import { OMNI_AGENT_TASK_CHAT_LABEL } from "@/lib/omniAgentsApi";
import { getFocusedTask, openTask, resetTaskFocusForTesting } from "@/store/taskFocus";
import { TaskComposerTray } from "./TaskComposerTray";

vi.mock("@/lib/factoryApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getTicket: vi.fn(),
}));
vi.mock("./TaskDetail", () => ({ TaskDetail: () => null }));

afterEach(() => {
  resetTaskFocusForTesting();
  vi.mocked(getTicket).mockReset();
});

function renderTray(labels: Record<string, string>) {
  const client = new QueryClient();
  client.setQueryData(["session", "conv_1"], { id: "conv_1", projectId: "p-agent", labels });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <TaskComposerTray conversationId="conv_1" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("TaskComposerTray", () => {
  it("focuses a chat about one task on it where nothing stored the focus", async () => {
    vi.mocked(getTicket).mockResolvedValue({
      id: "t-7",
      number: 7,
      title: "Ship the export",
    } as Awaited<ReturnType<typeof getTicket>>);
    renderTray({ [OMNI_AGENT_TASK_CHAT_LABEL]: "t-7" });
    const tray = await screen.findByTestId("composer-task-tray");
    // The header names the task by its title, never its board number.
    expect(tray).toHaveTextContent("Chatting aboutShip the export");
    expect(tray).not.toHaveTextContent(/Chatting about T-/);
    expect(getTicket).toHaveBeenCalledWith("p-agent", "t-7");
    expect(getFocusedTask("conv_1")).toEqual({
      projectId: "p-agent",
      ticketId: "t-7",
      number: 7,
      title: "Ship the export",
    });
    // The chat stays about its task.
    expect(screen.queryByRole("button", { name: "Stop chatting about this task" })).toBeNull();
  });

  it("keeps the stored focus of a chat about one task without a lookup", () => {
    openTask("conv_1", { projectId: "p-agent", ticketId: "t-7", number: 7, title: "Export" });
    renderTray({ [OMNI_AGENT_TASK_CHAT_LABEL]: "t-7" });
    expect(screen.getByTestId("composer-task-tray")).toHaveTextContent("Export");
    expect(getTicket).not.toHaveBeenCalled();
  });

  it("lets any other chat stop chatting about its task", () => {
    openTask("conv_1", { projectId: "p-agent", ticketId: "t-7", number: 7, title: "Export" });
    renderTray({});
    expect(screen.getByRole("button", { name: "Stop chatting about this task" })).toBeVisible();
    expect(getTicket).not.toHaveBeenCalled();
  });
});
