import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";
import { groupTasks } from "./taskGrouping";
import { TaskList } from "./TaskList";

const api = vi.hoisted(() => ({ getOmniAgentsWorking: vi.fn() }));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...api,
}));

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
    ...overrides,
  };
}

afterEach(cleanup);

it("spins only the open tasks a worker has a turn running on", async () => {
  // The server lists every ticket a running worker is linked to, a finished one included.
  api.getOmniAgentsWorking.mockResolvedValue({
    agents: ["p-agent"],
    tasks: ["running", "done", "asking"].map((id) => ({ project_id: "p-agent", ticket_id: id })),
  });
  const tasks = [
    task("running"),
    task("idle"),
    task("done", {
      state: "done",
      stage: { id: "done", name: "Done", is_complete: true, outcome: "done" },
    }),
    task("asking", { needs_you: true }),
    // The same ticket id on another board isn't the one running.
    task("other", { project_id: "p-other" }),
  ];
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <TaskList
          groups={groupTasks(tasks, "state")}
          grouping="state"
          doneDays={7}
          doneFold={{ open: true, onOpenChange: () => undefined }}
          onOpen={() => undefined}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  const working = await screen.findByTestId("task-row-working-running");
  expect(working.getAttribute("aria-label")).toBe("Working");
  expect(screen.getByTestId("global-task-running")).not.toHaveTextContent("In progress");
  for (const id of ["idle", "done", "asking", "other"]) {
    expect(screen.getByTestId(`global-task-${id}`)).toBeTruthy();
    expect(screen.queryByTestId(`task-row-working-${id}`)).toBeNull();
  }
  expect(screen.getByLabelText("Done")).toBeTruthy();
  expect(screen.getByLabelText("Needs you")).toBeTruthy();
});
