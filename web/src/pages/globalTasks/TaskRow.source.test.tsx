import { cleanup, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";
import { rowSourceOf, viaLabelSource } from "./taskSource";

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

function withLabels(labels: { key: string; value: string }[]): Partial<GlobalTask> {
  return { labels };
}

afterEach(cleanup);

it("reads an older via label's service and automation as a source of the same kind", () => {
  expect(
    viaLabelSource(
      task(
        withLabels([
          { key: "source", value: "via Slack · Watch channel" },
          { key: "source_link", value: "https://chat.example.com/p2" },
          { key: "assignee", value: "Builder" },
        ]),
      ),
    ),
  ).toEqual({
    kind: "slack",
    name: "Slack",
    where: null,
    who: null,
    when: null,
    url: "https://chat.example.com/p2",
    quote: null,
    automation: null,
  });
  expect(
    viaLabelSource(task(withLabels([{ key: "source", value: "via Schedule · Daily" }])))?.kind,
  ).toBe("schedule");
  expect(
    viaLabelSource(task(withLabels([{ key: "source", value: "via PagerDuty · Triage" }])))?.kind,
  ).toBe("pagerduty");
});

it("gives no source for a via label that names no known kind, or no label", () => {
  expect(
    viaLabelSource(task(withLabels([{ key: "source", value: "via Omnigent · Sweep" }]))),
  ).toBeNull();
  expect(viaLabelSource(task(withLabels([{ key: "priority", value: "high" }])))).toBeNull();
  expect(rowSourceOf(task({}))).toBeNull();
});

it("never makes a link of a non-web scheme from an older via label", () => {
  const derived = viaLabelSource(
    task(
      withLabels([
        { key: "source", value: "via Slack · Watch channel" },
        { key: "source_link", value: "javascript:alert(1)" },
      ]),
    ),
  );
  expect(derived?.url).toBeNull();
});

it("prefers a task's own source object over its older via label", () => {
  const own = {
    kind: "gmail",
    name: "Gmail",
    where: null,
    who: null,
    when: null,
    url: null,
    quote: null,
    automation: null,
  };
  expect(
    rowSourceOf(
      task({ source: own, ...withLabels([{ key: "source", value: "via Slack · Watch" }]) }),
    ),
  ).toBe(own);
});

it("shows the row's source mark from an older via label, with no via line", () => {
  render(
    <MemoryRouter>
      <TaskRow
        task={task(
          withLabels([
            { key: "source", value: "via PagerDuty · Triage incidents" },
            { key: "source_link", value: "https://chat.example.com/p2" },
          ]),
        )}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />
    </MemoryRouter>,
  );
  const cell = screen.getByTestId("task-row-source-cell-t-1");
  expect(within(cell).getByRole("img", { name: "From PagerDuty" })).toBeInTheDocument();
  // The old line is gone: no trigger text and no Source link under the row.
  expect(screen.queryByTestId("task-row-trigger-t-1")).toBeNull();
  expect(screen.queryByTestId("task-row-source-link-t-1")).toBeNull();
  expect(screen.queryByTestId("task-row-source-t-1")).toBeNull();
  expect(screen.queryByText("via PagerDuty · Triage incidents")).toBeNull();
});

it("shows no source line or mark on a row without a source", () => {
  render(
    <MemoryRouter>
      <TaskRow task={task({})} onOpen={() => undefined} context={{ viewerId: ME }} />
    </MemoryRouter>,
  );
  expect(screen.queryByTestId("task-row-source-t-1")).toBeNull();
  expect(screen.getByTestId("task-row-source-cell-t-1")).toBeEmptyDOMElement();
});
