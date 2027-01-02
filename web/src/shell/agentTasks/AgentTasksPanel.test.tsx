import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AgentTasksPanel } from "./AgentTasksPanel";
import { TaskFocusTray } from "./TaskFocusTray";
import type { GlobalTask } from "@/lib/globalTasksApi";
import type { Goal } from "@/lib/goalsApi";

const listTasksMock = vi.fn();
const listAgentGoalsMock = vi.fn();
const getNeedsYouFeedMock = vi.fn();

vi.mock("@/lib/globalTasksApi", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    listTasks: (...args: unknown[]) => listTasksMock(...args),
  };
});

vi.mock("@/lib/goalsApi", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    listAgentGoals: (...args: unknown[]) => listAgentGoalsMock(...args),
  };
});

vi.mock("@/lib/needsYouApi", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    getNeedsYouFeed: (...args: unknown[]) => getNeedsYouFeedMock(...args),
  };
});

vi.mock("@/hooks/useViewerId", () => ({ useViewerId: () => "user-1" }));
vi.mock("@/hooks/useTaskFiledUpdates", () => ({ useTaskFiledUpdates: () => {} }));
vi.mock("@/hooks/useTaskWorkerUpdates", () => ({ useTaskWorkerUpdates: () => {} }));

const GOAL_A: Goal = {
  id: "goal-a",
  agent_id: "agent-1",
  title: "Zero silent turn losses",
  description: null,
  status: "active",
  priority: "high",
  created_by: "user",
  created_at: 1000,
  updated_at: 2000,
  active_tasks: 1,
  done_tasks: 2,
  needs_you_count: 0,
  projects_count: 0,
};

function makeTask(id: string, title: string, goal: Goal | null): GlobalTask {
  return {
    id,
    number: 1,
    project_id: "proj-1",
    project_name: "Reliability",
    title,
    latest_update: "",
    stage: { id: "in_progress", name: "In progress", is_complete: false, outcome: null },
    state: "in_progress",
    lifecycle_state: "running",
    canceled: false,
    requested_by: "user-1",
    owner_id: "user-1",
    agent: "Reliability",
    agent_id: "agent-1",
    target_date: null,
    created_at: 1000,
    updated_at: 2000,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    goal_id: goal?.id ?? null,
    goal: goal ? { id: goal.id, title: goal.title, status: goal.status } : null,
  };
}

beforeEach(() => {
  listTasksMock.mockReset();
  listAgentGoalsMock.mockReset();
  getNeedsYouFeedMock.mockReset();

  listAgentGoalsMock.mockResolvedValue([GOAL_A]);
  getNeedsYouFeedMock.mockResolvedValue({ items: [], systemic_banners: [], open_count: 0 });
  listTasksMock.mockResolvedValue({
    data: [
      makeTask("t-goal", "Add host-restart recovery test", GOAL_A),
      makeTask("t-other", "Unrelated ad-hoc cleanup", null),
    ],
    recovery_asks: [],
  });
});

describe("AgentTasksPanel", () => {
  it("pins Goals above Tasks and filters Tasks when a Goal is clicked", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <AgentTasksPanel agentId="agent-1" projectId="proj-1" />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const goalButton = await screen.findByRole("button", {
      name: /Zero silent turn losses/i,
      pressed: false,
    });
    expect(goalButton).toBeInTheDocument();
    expect(await screen.findByText("Add host-restart recovery test")).toBeInTheDocument();
    expect(screen.getByText("Unrelated ad-hoc cleanup")).toBeInTheDocument();

    fireEvent.click(goalButton);

    expect(await screen.findByText("Add host-restart recovery test")).toBeInTheDocument();
    expect(screen.queryByText("Unrelated ad-hoc cleanup")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Clear goal filter/i }));
    await waitFor(() => {
      expect(screen.getByText("Unrelated ad-hoc cleanup")).toBeInTheDocument();
    });
  });

  it("hides global paused-work banners when a brand-new agent has no affected tasks", async () => {
    listTasksMock.mockResolvedValue({ data: [], projects: [], truncated: false });
    getNeedsYouFeedMock.mockResolvedValue({
      items: [],
      open_count: 1,
      systemic_banners: [
        {
          id: "stalled:other-agent",
          kind: "stalled",
          title: "Tasks stopped making progress",
          detail: "These tasks made no progress for a while.",
          affected_task_ids: ["task-on-other-agent"],
          affected_count: 1,
          action_label: "Retry",
          action_url: null,
          can_bulk_unblock: true,
        },
      ],
    });

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <AgentTasksPanel agentId="brand-new-agent" projectId="brand-new-agent" />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(listTasksMock).toHaveBeenCalled();
    });
    expect(screen.queryByText("Tasks stopped making progress")).toBeNull();
  });
});

describe("TaskFocusTray", () => {
  it("provides a one-click Back to <agent> control", () => {
    const onBack = vi.fn();
    render(
      <TaskFocusTray
        agentName="Reliability"
        taskTitle="Add host-restart recovery test"
        onBackToAgent={onBack}
      />,
    );
    fireEvent.click(screen.getByTestId("task-focus-back"));
    expect(onBack).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Back to Reliability")).toBeInTheDocument();
  });
});
