import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";

const ME = "me@example.com";

function task(overrides: Partial<GlobalTask>): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-agent",
    project_name: "Builder",
    title: "Plan the trip",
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
    ...overrides,
  };
}

/** Words only, as speech input and axe's label-content-name-mismatch compare them. */
function words(text: string): string {
  return text
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim()
    .toLowerCase();
}

function Location() {
  return <div aria-label="Location">{useLocation().pathname}</div>;
}

afterEach(cleanup);

it("the project link's accessible name contains its visible text and the project name", async () => {
  render(
    <MemoryRouter initialEntries={["/inbox"]}>
      <TaskRow
        task={task({ task_project: { id: "p-build", name: "New build" } })}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />
      <Routes>
        <Route path="*" element={<Location />} />
      </Routes>
    </MemoryRouter>,
  );
  const link = screen.getByTestId("task-row-task-project-t-1");
  expect(link).toHaveTextContent("▦ Project · Open →");

  let accessibleName = "";
  screen.getByRole("button", {
    name: (name, element) => {
      if (element === link) accessibleName = name;
      return element === link;
    },
  });
  // WCAG 2.5.3 Label in Name: saying the visible words must match the control.
  const visible = words(link.textContent ?? "");
  expect(words(accessibleName).slice(0, visible.length)).toBe(visible);
  expect(accessibleName).toContain("New build");

  await userEvent.click(link);
  expect(screen.getByLabelText("Location")).toHaveTextContent("/projects/New%20build");
});
