import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";
import { taskSource } from "./taskSource";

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

it("reads the trigger and the web link from the task's labels", () => {
  expect(
    taskSource(
      task(
        withLabels([
          { key: "source", value: "via Slack · Watch channel" },
          { key: "source_link", value: "https://chat.example.com/p2" },
          { key: "assignee", value: "Builder" },
        ]),
      ),
    ),
  ).toEqual({ trigger: "via Slack · Watch channel", url: "https://chat.example.com/p2" });
});

it("gives no source for a task whose labels record neither", () => {
  expect(taskSource(task(withLabels([{ key: "priority", value: "high" }])))).toBeNull();
  expect(taskSource(task({}))).toBeNull();
});

it("never makes a link of a non-web scheme", () => {
  expect(
    taskSource(task(withLabels([{ key: "source_link", value: "javascript:alert(1)" }]))),
  ).toBeNull();
});

it("shows the trigger and a link to the source on the row", () => {
  render(
    <MemoryRouter>
      <TaskRow
        task={task(
          withLabels([
            { key: "source", value: "via Slack · Watch channel" },
            { key: "source_link", value: "https://chat.example.com/p2" },
          ]),
        )}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />
    </MemoryRouter>,
  );
  expect(screen.getByTestId("task-row-trigger-t-1").textContent).toBe("via Slack · Watch channel");
  const link = screen.getByTestId("task-row-source-link-t-1");
  expect(link.getAttribute("href")).toBe("https://chat.example.com/p2");
  expect(link.getAttribute("rel")).toContain("noopener");
});

it("shows no source line on a row without a trigger or link", () => {
  render(
    <MemoryRouter>
      <TaskRow task={task({})} onOpen={() => undefined} context={{ viewerId: ME }} />
    </MemoryRouter>,
  );
  expect(screen.queryByTestId("task-row-source-t-1")).toBeNull();
});
