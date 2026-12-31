import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";

const ME = "me@example.com";

const TASK: GlobalTask = {
  id: "t-1",
  number: 1,
  project_id: "p-agent",
  project_name: "Builder",
  title: "Quarterly review deck",
  latest_update: "",
  stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
  state: "in_progress",
  canceled: false,
  requested_by: ME,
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
  task_project: { id: "p-reports", name: "Reporting" },
};

function Where() {
  return <span data-testid="where">{useLocation().pathname}</span>;
}

function renderRow(onOpen = vi.fn()) {
  render(
    <MemoryRouter initialEntries={["/inbox"]}>
      <TaskRow task={TASK} onOpen={onOpen} context={{ viewerId: ME }} />
      <Routes>
        <Route path="*" element={<Where />} />
      </Routes>
    </MemoryRouter>,
  );
  return onOpen;
}

afterEach(cleanup);

// WCAG 2.5.8: on its ~17px text line the button needs 4px padding each side to
// reach 24px; the negative margin keeps the row unchanged. jsdom has no layout,
// so this checks the classes; axe target-size checks the rendered size.
it("gives the Project · Open button a 24px-tall target without moving the row", () => {
  renderRow();
  const button = screen.getByTestId(`task-row-task-project-${TASK.id}`);
  expect(button.classList).toContain("py-1");
  expect(button.classList).toContain("-my-1");
});

it("still opens the project, not the task, when its taller target is clicked", () => {
  const onOpen = renderRow();
  fireEvent.click(screen.getByTestId(`task-row-task-project-${TASK.id}`));
  expect(onOpen).not.toHaveBeenCalled();
  expect(screen.getByTestId("where").textContent).not.toBe("/inbox");
});
