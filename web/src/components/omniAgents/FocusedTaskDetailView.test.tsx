// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/apiError";
import type * as factoryApiModule from "@/lib/factoryApi";
import type * as globalTasksApiModule from "@/lib/globalTasksApi";
import { FocusedTaskDetailView } from "./FocusedTaskDetailView";

const getGlobalTaskMock = vi.fn();
const retryGlobalTaskMock = vi.fn();
const getTicketMock = vi.fn();
const openTaskChatMock = vi.fn();

vi.mock("@/lib/globalTasksApi", async (importOriginal) => {
  const actual = await importOriginal<typeof globalTasksApiModule>();
  return {
    ...actual,
    getGlobalTask: (...args: unknown[]) => getGlobalTaskMock(...args),
    retryGlobalTask: (...args: unknown[]) => retryGlobalTaskMock(...args),
  };
});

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
    getGlobalTaskMock.mockReset();
    retryGlobalTaskMock.mockReset();
    getTicketMock.mockReset();
    openTaskChatMock.mockReset();
  });

  it("loads an agent task from GET /v1/factory/tasks/{task_id} with status, goal, and updates", async () => {
    getGlobalTaskMock.mockResolvedValue({
      task: {
        id: "task-42",
        number: null,
        project_id: "agent-1",
        project_name: "Release QA",
        title: "Confirm rollout window before tagging v2.4",
        description: "Verify staging health and confirm the v2.4 release window.",
        latest_update: "Staging verification completed; awaiting release window confirmation.",
        change_summary: "Staging verification completed.",
        result_summary: "All smoke checks passed.",
        stage: { id: "waiting_on_user", name: "Needs you", is_complete: false, outcome: null },
        state: "needs_you",
        lifecycle_state: "waiting_on_user",
        canceled: false,
        requested_by: "me@example.com",
        owner_id: "me@example.com",
        agent: "Release QA",
        agent_id: "agent-1",
        target_date: null,
        priority: "high",
        created_at: 1700000000,
        updated_at: 1700000100,
        ask: null,
        needs_you: true,
        needs_human: null,
        mine: true,
        goal: { id: "goal-1", title: "Keep weekly release checklist green", status: "active" },
      },
      needs_you: [
        {
          id: "ny-1",
          item_kind: "question",
          status: "open",
          title: "Confirm rollout window",
          body: "Should we tag v2.4 today at 2pm?",
          created_at: 1700000050,
          updated_at: 1700000050,
        },
      ],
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
              projectId: "agent-1",
              ticketId: "task-42",
              number: null,
              title: "Confirm rollout window before tagging v2.4",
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

    await waitFor(() => {
      expect(screen.getByTestId("focused-task-status").textContent).toBe("Needs you");
    });
    expect(getTicketMock).not.toHaveBeenCalled();
    expect(screen.getByTestId("focused-task-goal").textContent).toBe(
      "Keep weekly release checklist green",
    );
    expect(screen.getByTestId("focused-task-ask").textContent).toContain(
      "Should we tag v2.4 today at 2pm?",
    );
    expect(screen.getByTestId("focused-task-latest-update").textContent).toContain(
      "Staging verification completed; awaiting release window confirmation.",
    );
    expect(screen.getByTestId("focused-task-result").textContent).toContain(
      "All smoke checks passed.",
    );
    expect(screen.getByTestId("focused-task-description").textContent).toContain(
      "Verify staging health and confirm the v2.4 release window.",
    );
    expect(screen.queryByText(/Could not load full task details/i)).toBeNull();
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

  it("falls back to Factory ticket detail when GET /v1/factory/tasks/{id} returns 404", async () => {
    getGlobalTaskMock.mockRejectedValue(new ApiError("Not found", 404, "not_found"));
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
            onBackToList={vi.fn()}
            onBackToChat={vi.fn()}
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
    expect(screen.getByTestId("focused-task-unmapped-goal").textContent).toContain(
      "No goal linked",
    );
    expect(screen.queryByText(/No tasks yet/i)).toBeNull();
    expect(screen.queryByTestId("focused-task-retry-button")).toBeNull();
  });

  it("offers a Retry button for stuck tasks and dispatches via retryGlobalTask", async () => {
    getGlobalTaskMock.mockResolvedValue({
      task: {
        id: "task-stuck-1",
        number: null,
        project_id: "agent-1",
        project_name: "Release QA",
        title: "Investigate stalled worker",
        description: "Re-run after stall.",
        latest_update: "No progress for over 10 minutes.",
        stage: { id: "stuck", name: "Stuck", is_complete: false, outcome: null },
        state: "needs_you",
        lifecycle_state: "stuck",
        canceled: false,
        requested_by: "me@example.com",
        owner_id: "me@example.com",
        agent: "Release QA",
        agent_id: "agent-1",
        target_date: null,
        priority: "high",
        created_at: 1700000000,
        updated_at: 1700000100,
        ask: null,
        needs_you: true,
        needs_human: null,
        mine: true,
      },
      needs_you: [],
    });
    retryGlobalTaskMock.mockResolvedValue({ id: "task-stuck-1", lifecycle_state: "running" });

    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter>
          <FocusedTaskDetailView
            task={{
              projectId: "agent-1",
              ticketId: "task-stuck-1",
              number: null,
              title: "Investigate stalled worker",
            }}
            agentId="agent-1"
            agentName="Release QA"
            conversationId="conv-1"
            onBackToList={vi.fn()}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const retryBtn = await screen.findByTestId("focused-task-retry-button");
    expect(retryBtn.textContent).toContain("Retry");
    fireEvent.click(retryBtn);
    await waitFor(() => {
      expect(retryGlobalTaskMock).toHaveBeenCalledWith("task-stuck-1");
    });
  });
});
