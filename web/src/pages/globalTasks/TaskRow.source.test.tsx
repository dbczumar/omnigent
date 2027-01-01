import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";
import { rowSourceOf } from "./taskSource";

const ME = "me@example.com";

function task(overrides: Partial<GlobalTask>): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-agent",
    project_name: "Builder",
    title: "Reply to a teammate",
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

it("returns the structured source object when present and null otherwise", () => {
  const own = {
    kind: "gmail" as const,
    name: "Gmail",
    where: null,
    who: null,
    when: null,
    url: null,
    quote: null,
    automation: null,
  };
  expect(rowSourceOf(task({ source: own }))).toBe(own);
  expect(rowSourceOf(task({}))).toBeNull();
  // Free-text via labels are not regex-parsed in v2.
  expect(
    rowSourceOf(task({ labels: [{ key: "source", value: "via Slack · Watch channel" }] })),
  ).toBeNull();
});

it("renders the row's source mark from the structured source field", () => {
  render(
    <MemoryRouter>
      <TaskRow
        task={task({
          source: {
            kind: "pagerduty",
            name: "PagerDuty",
            where: "ENG - On-Call",
            who: null,
            when: null,
            url: "https://pagerduty.example.com/incidents/1",
            quote: null,
            automation: { id: "auto-1", name: "Triage incidents" },
          },
        })}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />
    </MemoryRouter>,
  );
  const cell = screen.getByTestId("task-row-source-cell-t-1");
  expect(within(cell).getByRole("img", { name: "From PagerDuty" })).toBeInTheDocument();
});
