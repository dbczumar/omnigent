import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";

const ME = "me@example.com";

const BASE: GlobalTask = {
  id: "t-1",
  number: 1,
  project_id: "p-agent",
  project_name: "Omni",
  title: "Choose the launch headline",
  latest_update: "",
  stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
  state: "in_progress",
  canceled: false,
  requested_by: ME,
  owner_id: null,
  agent: "Omni",
  agent_id: "p-agent",
  target_date: null,
  created_at: 0,
  updated_at: 0,
  ask: null,
  needs_you: false,
  needs_human: null,
  mine: true,
  stuck: false,
};

/** A question waiting on the viewer, with choices answered right in the row. */
const ASKED: GlobalTask = {
  ...BASE,
  ask: {
    reason: "question",
    question: "Which headline should we use?",
    responders: [ME],
    options: ["Faster setup", "Built for teams"],
  },
  needs_you: true,
  needs_human: "Which headline should we use?",
};

/** A task realized through a project, whose row links to that project. */
const WITH_PROJECT: GlobalTask = {
  ...BASE,
  id: "t-2",
  title: "Ship the onboarding flow",
  task_project: { id: "p-onboarding", name: "Onboarding" },
};

afterEach(cleanup);

function renderRow(task: GlobalTask, onOpen: (task: GlobalTask) => void = () => undefined) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <TaskRow task={task} onOpen={onOpen} context={{ viewerId: ME }} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function axeViolations(container: HTMLElement) {
  const results = await axe.run(container, {
    runOnly: { type: "rule", values: ["nested-interactive", "button-name"] },
  });
  return results.violations.map((violation) => violation.id);
}

it.each([
  ["a waiting question with choices", ASKED],
  ["a task with a project link", WITH_PROJECT],
])("puts no control inside another in %s", async (_label, task) => {
  const { container } = renderRow(task);
  expect(await axeViolations(container)).toEqual([]);
});

it("names the row's opener by the task's title alone", () => {
  renderRow(ASKED);
  const row = screen.getByTestId("global-task-t-1");
  const opener = within(row).getByRole("button", { name: "Choose the launch headline" });
  expect(opener.tagName).toBe("BUTTON");
  // The answers stay their own buttons, beside the opener rather than inside it.
  expect(within(row).getByRole("button", { name: "Faster setup" })).toBeInTheDocument();
  expect(opener).not.toContainElement(within(row).getByRole("button", { name: "Faster setup" }));
});

it.each(["{Enter}", " "])("opens the task once from the keyboard with %j", async (key) => {
  const user = userEvent.setup();
  const onOpen = vi.fn();
  renderRow(WITH_PROJECT, onOpen);
  const opener = screen.getByRole("button", { name: "Ship the onboarding flow" });
  await user.tab();
  expect(opener).toHaveFocus();
  await user.keyboard(key);
  expect(onOpen).toHaveBeenCalledTimes(1);
  expect(onOpen).toHaveBeenCalledWith(WITH_PROJECT);
});

it("still opens the task from a click anywhere on the row", () => {
  const onOpen = vi.fn();
  renderRow(WITH_PROJECT, onOpen);
  fireEvent.click(screen.getByTestId("task-row-subtitle-t-2"));
  expect(onOpen).toHaveBeenCalledTimes(1);
});

it("keeps the project link from opening the task", () => {
  const onOpen = vi.fn();
  renderRow(WITH_PROJECT, onOpen);
  fireEvent.click(screen.getByRole("button", { name: "Open project Onboarding" }));
  expect(onOpen).not.toHaveBeenCalled();
});
