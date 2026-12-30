import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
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

function renderList(tasks: GlobalTask[]) {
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
}

afterEach(() => {
  cleanup();
  api.getOmniAgentsWorking.mockReset();
});

it("spins a running task's state icon in the In progress blue, named by its step", async () => {
  api.getOmniAgentsWorking.mockResolvedValue({ agents: [], tasks: [] });
  renderList([
    task("running", { running: true, spinning: true, step: "Reading the release logs" }),
  ]);

  const icon = screen.getByTestId("task-row-working-running");
  expect(icon.getAttribute("aria-label")).toBe("Working now: Reading the release logs");
  const spinner = icon.querySelector("[data-testid='running-dot']");
  expect(spinner?.className).toContain("text-status-blue");
  expect(spinner?.className).not.toContain("text-muted-foreground");
  // The state icon is the spinner, not a second mark beside the title.
  expect(
    within(screen.getByTestId("global-task-running")).queryByLabelText("In progress"),
  ).toBeNull();
});

it("shows the running step on hover", async () => {
  api.getOmniAgentsWorking.mockResolvedValue({ agents: [], tasks: [] });
  renderList([
    task("stepped", { running: true, spinning: true, step: "Reading the release logs" }),
  ]);

  await userEvent.setup().hover(screen.getByTestId("task-row-working-stepped"));
  expect(await screen.findByRole("tooltip", {}, { timeout: 3000 })).toHaveTextContent(
    "Reading the release logs",
  );
});

it("falls back to the board's Working on hover when the step is empty", async () => {
  api.getOmniAgentsWorking.mockResolvedValue({ agents: [], tasks: [] });
  renderList([task("plain", { running: true, spinning: true, step: null })]);

  expect(screen.getByTestId("task-row-working-plain").getAttribute("aria-label")).toBe(
    "Working now",
  );
  await userEvent.setup().hover(screen.getByTestId("task-row-working-plain"));
  expect(await screen.findByRole("tooltip", {}, { timeout: 3000 })).toHaveTextContent(/^Working$/);
});

it("keeps the plain In progress icon on a task with no running worker, and no spinner on a question", async () => {
  api.getOmniAgentsWorking.mockResolvedValue({ agents: [], tasks: [] });
  renderList([
    task("idle", { running: false, spinning: false, step: "Stale step" }),
    task("asking", {
      running: true,
      spinning: false,
      step: "Waiting on a reply",
      needs_you: true,
      ask: {
        reason: "question",
        question: "Which branch?",
        responders: ["me"],
        options: [],
      },
    }),
  ]);

  expect(screen.queryByTestId("task-row-working-idle")).toBeNull();
  expect(within(screen.getByTestId("global-task-idle")).getByLabelText("In progress")).toBeTruthy();
  expect(screen.queryByTestId("task-row-working-asking")).toBeNull();
});
