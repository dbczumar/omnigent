import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";

const ME = "me@example.com";

const ASKED: GlobalTask = {
  id: "t-1",
  number: 1,
  project_id: "p-agent",
  project_name: "Omni",
  title: "Plan the trip",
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
  ask: {
    reason: "question",
    question: `@${ME} Which day trip? Waiting: the final plan. Meanwhile: writing the tests.`,
    responders: [ME],
  },
  needs_you: true,
  needs_human: "Which day trip?",
  mine: true,
  stuck: false,
};

afterEach(cleanup);

it("shows a waiting task's question alone, leaving its context to the task", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <TaskRow task={ASKED} onOpen={() => undefined} context={{ viewerId: ME }} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const question = screen.getByTestId("task-row-subtitle-t-1");
  expect(question).toHaveTextContent(/^Which day trip\?$/);
  expect(question.className).toContain("text-muted-foreground");
  const row = screen.getByTestId("global-task-t-1");
  expect(row).not.toHaveTextContent("Waiting: the final plan");
  expect(row).not.toHaveTextContent("Meanwhile: writing the tests");
  expect(screen.queryByTestId("task-row-ask-context-t-1")).toBeNull();
});

it("adds no context line to a question without one", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <TaskRow
          task={{ ...ASKED, ask: { ...ASKED.ask!, question: "Which day trip?" } }}
          onOpen={() => undefined}
          context={{ viewerId: ME }}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(screen.getByTestId("task-row-subtitle-t-1")).toHaveTextContent(/^Which day trip\?$/);
  expect(screen.queryByTestId("task-row-ask-context-t-1")).toBeNull();
});

it("names a task's agent once when it's the one the task went via", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <TaskRow
          task={{
            ...ASKED,
            ask: null,
            needs_you: false,
            needs_human: null,
            latest_update: "Drafted the plan.",
            agent: "Tester",
            agent_id: "p-tester",
            via: "Tester",
          }}
          onOpen={() => undefined}
          context={{ viewerId: ME }}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(screen.getByTestId("task-row-subtitle-t-1")).toHaveTextContent(
    /^Drafted the plan\.( · .*)?$/,
  );
  expect(screen.getByTestId("task-row-subtitle-t-1")).not.toHaveTextContent("Tester");
  expect(screen.getByTestId("task-row-details-t-1")).toHaveTextContent("via Tester");
  expect(screen.getByTestId("global-task-t-1").textContent?.match(/Tester/g)).toHaveLength(1);
});
