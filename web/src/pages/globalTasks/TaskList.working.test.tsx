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

it("spins only the tasks the server marks as spinning, with no worker needed", async () => {
  const tasks = [
    task("running", { spinning: true }),
    task("idle"),
    task("done", {
      state: "done",
      spinning: true,
      stage: { id: "done", name: "Done", is_complete: true, outcome: "done" },
    }),
    task("asking", { spinning: true, needs_you: true }),
  ];
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <TaskList
          groups={groupTasks(tasks, "state")}
          grouping="state"
          doneFold={{ open: true, onOpenChange: () => undefined }}
          onOpen={() => undefined}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  const working = await screen.findByTestId("task-row-working-running");
  expect(working.getAttribute("aria-label")).toBe("Working now");
  expect(screen.getByTestId("global-task-running")).not.toHaveTextContent("In progress");
  for (const id of ["idle", "done", "asking"]) {
    expect(screen.getByTestId(`global-task-${id}`)).toBeTruthy();
    expect(screen.queryByTestId(`task-row-working-${id}`)).toBeNull();
  }
});
