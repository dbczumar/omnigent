import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";
import { groupTasks } from "./taskGrouping";
import { TaskList } from "./TaskList";

function task(id: string, overrides: Partial<GlobalTask> = {}): GlobalTask {
  return {
    id,
    number: 1,
    project_id: "p-agent",
    project_name: "Builder",
    title: `Task ${id}`,
    latest_update: "",
    stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: "me@example.com",
    owner_id: null,
    agent: "Builder",
    agent_id: "p-agent",
    target_date: null,
    created_at: 0,
    updated_at: 0,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    stuck: false,
    running: false,
    spinning: false,
    ...overrides,
  };
}

afterEach(cleanup);

function renderList(tasks: GlobalTask[], hiddenTaskIds?: ReadonlySet<string>) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <TaskList
          groups={groupTasks(tasks, "state")}
          grouping="state"
          hiddenTaskIds={hiddenTaskIds}
          doneFold={{ open: true, onOpenChange: () => undefined }}
          onOpen={() => undefined}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

it("shows the goal a task advances as a quiet chip, and none when it has no goal", () => {
  renderList([
    task("linked", { goal_id: "g-1", goal: { id: "g-1", title: "Ship the beta" } }),
    task("loose"),
  ]);

  expect(screen.getByTestId("task-row-goal-linked")).toHaveTextContent("Ship the beta");
  expect(screen.queryByTestId("task-row-goal-loose")).toBeNull();
});

it("leaves out the hidden tasks from every group", () => {
  renderList(
    [task("shown"), task("hidden"), task("hiddenDone", { state: "done" })],
    new Set(["hidden", "hiddenDone"]),
  );

  expect(screen.getByTestId("global-task-shown")).toBeTruthy();
  expect(screen.queryByTestId("global-task-hidden")).toBeNull();
  expect(screen.queryByTestId("global-task-hiddenDone")).toBeNull();
});
