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
  const question = screen.getByTestId("task-row-question-t-1");
  expect(question).toHaveTextContent(/^Which day trip\?$/);
  // It's why the row needs you, so it reads like the title rather than muted.
  expect(question).toHaveClass("text-ui", "text-foreground");
  // The context stays out of the row's text and its hover alike.
  const row = screen.getByTestId("global-task-t-1");
  expect(row).not.toHaveTextContent("Waiting: the final plan");
  expect(row).not.toHaveTextContent("Meanwhile: writing the tests");
  expect(row.getAttribute("title") ?? "").not.toContain("Waiting: the final plan");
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
  expect(screen.getByTestId("task-row-question-t-1")).toHaveTextContent(/^Which day trip\?$/);
  expect(screen.queryByTestId("task-row-ask-context-t-1")).toBeNull();
});

it("names a task's agent once in its hover, when it's the one the task went via", () => {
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
  // The hover joins the update and the via with " · "; the agent cell's name is its own title.
  const row = screen.getByTestId("global-task-t-1");
  expect(row.getAttribute("title")).toBe("Drafted the plan. · via Tester");
  expect(row.getAttribute("title")?.match(/Tester/g)).toHaveLength(1);
  expect(screen.queryByTestId("task-row-subtitle-t-1")).toBeNull();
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

it("puts a hand-off, a cost and no progress count in the row's hover", () => {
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
  // Done and in-progress rows have no second line: the hand-off, cost and the rest are the hover.
  const row = screen.getByTestId("global-task-t-1");
  expect(row.querySelectorAll('[data-testid^="task-row-subtitle-"]')).toHaveLength(0);
  expect(row.getAttribute("title")).toMatch(/^Handed to Builder · waiting to start · .*\$2\.45$/);
  expect(row.textContent).not.toMatch(/done/);
});

it("shows an older server's stuck task without a Stuck pill, with its reason in the hover", () => {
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
  expect(screen.getByTestId("global-task-t-1").getAttribute("title")).toBe(
    "its thread has no machine to run on",
  );
});
