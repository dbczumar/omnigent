import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { GlobalTasksPage } from "./GlobalTasksPage";
import type { GlobalTask } from "@/lib/globalTasksApi";
import type { Goal } from "@/lib/goalsApi";
import type { SystemicBlockerGroup } from "@/lib/needsYouApi";

const listTasksMock = vi.fn();
const listGlobalGoalsMock = vi.fn();
const getNeedsYouFeedMock = vi.fn();
const bulkUnblockMock = vi.fn();
const listOmniAgentsMock = vi.fn();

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
    listGlobalGoals: (...args: unknown[]) => listGlobalGoalsMock(...args),
  };
});

vi.mock("@/lib/needsYouApi", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    getNeedsYouFeed: (...args: unknown[]) => getNeedsYouFeedMock(...args),
    bulkUnblockSystemicBlocker: (...args: unknown[]) => bulkUnblockMock(...args),
  };
});

vi.mock("@/lib/omniAgentsApi", async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    listOmniAgents: (...args: unknown[]) => listOmniAgentsMock(...args),
  };
});

vi.mock("@/hooks/useViewerId", () => ({ useViewerId: () => "user-1" }));
vi.mock("@/hooks/useTaskFiledUpdates", () => ({ useTaskFiledUpdates: () => {} }));
vi.mock("@/hooks/useTaskWorkerUpdates", () => ({ useTaskWorkerUpdates: () => {} }));

const GOAL_KPI: Goal = {
  id: "goal-kpi",
  agent_id: "agent-1",
  agent_name: "Reliability",
  title: "Keep error rate under 1%",
  description: "Track and fix top mid-session error causes.",
  status: "active",
  priority: "high",
  created_by: "user",
  created_at: 1000,
  updated_at: 2000,
  active_tasks: 2,
  done_tasks: 4,
  needs_you_count: 1,
  projects_count: 0,
};

function makeTask(overrides: Partial<GlobalTask> = {}): GlobalTask {
  return {
    id: "task-1",
    number: 1,
    project_id: "proj-1",
    project_name: "Reliability",
    title: "Investigate top mid-session error cause",
    latest_update: "Root-caused host restart drops.",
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
    goal_id: GOAL_KPI.id,
    goal: { id: GOAL_KPI.id, title: GOAL_KPI.title, status: "active" },
    ...overrides,
  };
}

function renderPage(initialEntry = "/inbox") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <GlobalTasksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  listTasksMock.mockReset();
  listGlobalGoalsMock.mockReset();
  getNeedsYouFeedMock.mockReset();
  bulkUnblockMock.mockReset();
  listOmniAgentsMock.mockReset();

  listGlobalGoalsMock.mockResolvedValue([GOAL_KPI]);
  listOmniAgentsMock.mockResolvedValue([]);
  getNeedsYouFeedMock.mockResolvedValue({ items: [], systemic_banners: [], open_count: 0 });
  listTasksMock.mockResolvedValue({
    data: [
      makeTask({ id: "task-1", title: "Investigate top mid-session error cause" }),
      makeTask({
        id: "task-2",
        title: "Ad-hoc release notes check",
        goal_id: null,
        goal: null,
      }),
    ],
    recovery_asks: [],
  });
});

describe("GlobalTasksPage", () => {
  it("renders segmented Tasks | Goals subtabs and switches cleanly via View tasks", async () => {
    renderPage();

    expect(await screen.findByText("Investigate top mid-session error cause")).toBeInTheDocument();
    expect(screen.getByText("Ad-hoc release notes check")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("global-subtab-goals"));
    expect(await screen.findByText("Keep error rate under 1%")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /View tasks/i }));

    await waitFor(() => {
      expect(screen.getByTestId("global-subtab-tasks")).toHaveAttribute("aria-selected", "true");
    });
    expect(await screen.findByText("Investigate top mid-session error cause")).toBeInTheDocument();
    expect(screen.queryByText("Ad-hoc release notes check")).not.toBeInTheDocument();
  });

  it("renders systemic blockers banner and invokes bulk unblock with group_key", async () => {
    const blocker: SystemicBlockerGroup = {
      id: "blk-budget",
      group_key: "budget:default",
      kind: "model_budget",
      title: "Model budget spent",
      detail: "Switch to an available default model to resume.",
      affected_task_ids: ["task-1"],
      affected_count: 1,
      action_label: "Unblock & resume all (1)",
      can_bulk_unblock: true,
    };
    getNeedsYouFeedMock.mockResolvedValue({
      items: [],
      systemic_banners: [blocker],
      open_count: 1,
    });
    bulkUnblockMock.mockResolvedValue({ resumed_count: 1, task_ids: ["task-1"] });

    renderPage();

    expect(await screen.findByText("Model budget spent")).toBeInTheDocument();
    // task-1 is absorbed into the banner so it isn't duplicated in the list.
    expect(screen.queryByText("Investigate top mid-session error cause")).not.toBeInTheDocument();
    expect(screen.getByText("Ad-hoc release notes check")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Unblock & resume all/i }));
    await waitFor(() => {
      expect(bulkUnblockMock).toHaveBeenCalledWith("budget:default");
    });
  });
});
