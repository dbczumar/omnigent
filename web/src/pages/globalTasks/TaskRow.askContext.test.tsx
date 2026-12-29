import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";

import { shortQuestion, TaskRow } from "./TaskList";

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
    /^Drafted the plan\. · via Tester$/,
  );
  expect(screen.getByTestId("global-task-t-1").textContent?.match(/Tester/g)).toHaveLength(1);
});

describe("shortQuestion", () => {
  it("drops the lead-up before the question", () => {
    expect(shortQuestion("I drafted the notes. Should I ship them?")).toBe("Should I ship them?");
  });

  it("drops the text after the question", () => {
    expect(shortQuestion("I drafted the notes. Should I ship them? Options below.")).toBe(
      "Should I ship them?",
    );
  });

  it("ignores a '?' inside backticks", () => {
    expect(shortQuestion("Run `git status?` first. Should I ship them? Options below.")).toBe(
      "Should I ship them?",
    );
  });

  it("keeps an abbreviation, a URL's query and code periods inside the question", () => {
    expect(shortQuestion("Should I pin a version, e.g. Lodash 1.4?")).toBe(
      "Should I pin a version, e.g. Lodash 1.4?",
    );
    expect(shortQuestion("Can you check https://x.io/s?q=1 and confirm?")).toBe(
      "Can you check https://x.io/s?q=1 and confirm?",
    );
    expect(shortQuestion("Run `a. B` then ship?")).toBe("Run `a. B` then ship?");
    expect(shortQuestion("Deploy plan: ship tonight?")).toBe("Deploy plan: ship tonight?");
  });

  it("leaves the question's own casing", () => {
    expect(shortQuestion("npm or yarn?")).toBe("npm or yarn?");
  });

  it("returns the text, flattened, when it asks nothing", () => {
    expect(shortQuestion("  Drafted\n the   notes.  ")).toBe("Drafted the notes.");
  });
});

it("puts a hand-off, a cost and no progress count on one gray line", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <TaskRow
          task={{
            ...ASKED,
            ask: null,
            needs_you: false,
            needs_human: null,
            agent: "Omni",
            agent_id: "p-agent",
            progress: { done: 1, total: 3, state: "in_progress" },
            hand_off: {
              agent: "Builder",
              session_id: "s-1",
              since: 0,
              started: false,
              stalled: false,
            },
          }}
          onOpen={() => undefined}
          context={{ viewerId: ME, extraOf: () => "$2.45" }}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const row = screen.getByTestId("global-task-t-1");
  expect(row.querySelectorAll('[data-testid^="task-row-subtitle-"]')).toHaveLength(1);
  expect(screen.queryByTestId("task-row-details-t-1")).toBeNull();
  expect(screen.queryByTestId("task-row-hand-off-t-1")).toBeNull();
  const line = screen.getByTestId("task-row-subtitle-t-1");
  expect(line).toHaveTextContent(/^Handed to Builder · waiting to start · /);
  expect(screen.getByTestId("task-row-extra-t-1")).toHaveTextContent("$2.45");
  expect(line).toContainElement(screen.getByTestId("task-row-extra-t-1"));
  expect(row.textContent).not.toMatch(/done/);
});

it("shows an older server's stuck task without a Stuck pill, with its reason as the line", () => {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <TaskRow
          task={{
            ...ASKED,
            ask: null,
            needs_you: false,
            needs_human: null,
            stuck: true,
            stuck_reason: "its thread has no machine to run on",
            updated_at: Math.floor(Date.now() / 1000) - 3 * 60 * 60,
          }}
          onOpen={() => undefined}
          context={{ viewerId: ME }}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(screen.queryByTestId("task-row-stuck-t-1")).toBeNull();
  expect(screen.getByTestId("global-task-t-1")).not.toHaveTextContent(/Stuck/);
  expect(screen.getByTestId("task-row-subtitle-t-1")).toHaveTextContent(
    "its thread has no machine to run on",
  );
});
