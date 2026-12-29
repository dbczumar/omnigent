import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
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

afterEach(cleanup);

it.each([
  ["Question: ", task({ ask: { reason: "question", question: "q", responders: [ME] } })],
  ["Question on “Pick a day”: ", task({})],
])("a row's question brief %s starts the question with its text", (prefix, base) => {
  render(
    <MemoryRouter>
      <TaskRow
        task={{ ...base, latest_update: `${prefix}@${ME} Which day trip?` }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />
    </MemoryRouter>,
  );
  const row = screen.getByTestId("global-task-t-1");
  expect(row).toHaveTextContent(`${prefix}Which day trip?`);
  expect(row).not.toHaveTextContent(ME);
  expect(row).not.toHaveTextContent("you Which");
});
