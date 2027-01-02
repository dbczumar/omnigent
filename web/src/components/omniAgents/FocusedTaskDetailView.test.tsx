// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as factoryApiModule from "@/lib/factoryApi";
import { FocusedTaskDetailView } from "./FocusedTaskDetailView";

const getTicketMock = vi.fn();
const openTaskChatMock = vi.fn();

vi.mock("@/lib/factoryApi", async (importOriginal) => {
  const actual = await importOriginal<typeof factoryApiModule>();
  return {
    ...actual,
    getTicket: (...args: unknown[]) => getTicketMock(...args),
  };
});

vi.mock("@/pages/globalTasks/openGlobalTask", () => ({
  openTaskChat: (...args: unknown[]) => openTaskChatMock(...args),
}));

afterEach(cleanup);

describe("FocusedTaskDetailView", () => {
  beforeEach(() => {
    getTicketMock.mockReset();
    openTaskChatMock.mockReset();
  });

  it("renders the selected task's real details, status, and open ask without empty workflow copy", async () => {
    getTicketMock.mockResolvedValue({
      id: "ticket-9",
      number: 9,
      title: "Verify Q2 staging rollout checklist",
      description: "Run smoke checks across all staging endpoints before promotion.",
      stage_id: "in_progress",
      labels: [],
      latest_update: "Smoke checks running on staging-us-west.",
      requested_by: "me@example.com",
      comment_count: 1,
      last_position: 2,
      updated_at: 1700000000,
      priority: 2,
      ask: {
        reason: "question",
        question: "Proceed with canary promotion at 10am?",
        responders: ["me@example.com"],
      },
    });
    openTaskChatMock.mockResolvedValue(undefined);

    const onBackToList = vi.fn();
    const onBackToChat = vi.fn();

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter>
          <FocusedTaskDetailView
            task={{
              projectId: "proj-1",
              ticketId: "ticket-9",
              number: 9,
              title: "Verify Q2 staging rollout checklist",
            }}
            agentId="agent-1"
            agentName="Release QA"
            conversationId="conv-1"
            onBackToList={onBackToList}
            onBackToChat={onBackToChat}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.getByTestId("focused-task-title").textContent).toBe(
      "Verify Q2 staging rollout checklist",
    );
    await waitFor(() => {
      expect(screen.getByTestId("focused-task-status").textContent).toBe("Needs you");
    });
    expect(screen.getByTestId("focused-task-ask").textContent).toContain(
      "Proceed with canary promotion at 10am?",
    );
    expect(screen.getByTestId("focused-task-latest-update").textContent).toContain(
      "Smoke checks running on staging-us-west.",
    );
    expect(screen.getByTestId("focused-task-description").textContent).toContain(
      "Run smoke checks across all staging endpoints",
    );
    expect(screen.queryByText(/No tasks yet/i)).toBeNull();

    fireEvent.click(screen.getByTestId("focused-task-back-to-list"));
    expect(onBackToList).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("focused-task-back-to-chat"));
    expect(onBackToChat).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("focused-task-chat-button"));
    await waitFor(() => {
      expect(openTaskChatMock).toHaveBeenCalledTimes(1);
    });
    expect(onBackToChat).toHaveBeenCalledTimes(2);
  });
});
