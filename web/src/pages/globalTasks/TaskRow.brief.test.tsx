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
])("a row's hover keeps the question brief %s with its text", (prefix, base) => {
  render(
    <MemoryRouter>
      <TaskRow
        task={{ ...base, latest_update: `${prefix}@${ME} Which day trip?` }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />
    </MemoryRouter>,
  );
  // The latest update is the row's hover: the question's text, without the viewer's address.
  const hover = screen.getByTestId("global-task-t-1").getAttribute("title") ?? "";
  expect(hover).toContain(`${prefix}Which day trip?`);
  expect(hover).not.toContain(ME);
  expect(hover).not.toContain("you Which");
});

it.each([
  "Moved to Build",
  "Moved to Build (stage removed)",
  "Priority: high",
  "Priority: none",
  "Updated the ticket",
  "Linked pull requests",
  "Gave product-ok sign-off",
])("a row's hover leaves out board bookkeeping like %s", (update) => {
  render(
    <MemoryRouter>
      <TaskRow
        task={task({ latest_update: update })}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />
    </MemoryRouter>,
  );
  const hover = screen.getByTestId("global-task-t-1").getAttribute("title") ?? "";
  expect(hover).not.toContain(update);
});

it("a row's hover leaves out a move to a long stage name with punctuation", () => {
  const stage = "Waiting on security review: v1.2, then QA";
  render(
    <MemoryRouter>
      <TaskRow
        task={task({
          latest_update: `Moved to ${stage}`,
          stage: { id: "s-long", name: stage, is_complete: false, outcome: null },
        })}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />
    </MemoryRouter>,
  );
  expect(screen.getByTestId("global-task-t-1").getAttribute("title") ?? "").not.toContain(
    "Moved to",
  );
});

it("a row's hover keeps an update that moves something other than the task's stage", () => {
  render(
    <MemoryRouter>
      <TaskRow
        task={task({ latest_update: "Moved to Postgres" })}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />
    </MemoryRouter>,
  );
  expect(screen.getByTestId("global-task-t-1").getAttribute("title")).toContain(
    "Moved to Postgres",
  );
});
