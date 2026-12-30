import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { GlobalTask, WaitingSubtask } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";

const ME = "me@example.com";
const FIRST = "Ship `main` now:\n- ship it\n- hold for `v2`";
const SECOND = "Pick a *colour*:\n- blue\n- `green`";

function subtask(ticketId: string, question: string): WaitingSubtask {
  return {
    project_id: "p-agent",
    ticket_id: ticketId,
    number: null,
    title: "Sign off",
    ask: { reason: "question", question, responders: [ME] },
    needs_human: question,
  };
}

const FIRST_ASK = subtask("t-first", FIRST);
const SECOND_ASK = subtask("t-second", SECOND);

const TASK: GlobalTask = {
  id: "t-1",
  number: 1,
  project_id: "p-agent",
  project_name: "Omni",
  title: "Tidy the chat",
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
  ask: null,
  needs_you: true,
  needs_human: null,
  mine: true,
  stuck: false,
  waiting_on: FIRST_ASK,
  waiting_on_all: [FIRST_ASK, SECOND_ASK],
};

const client = new QueryClient();
function wrap(node: ReactNode) {
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("shows a closed row's question as one line of inline text, with no raw backticks", () => {
  render(wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />));
  const question = screen.getByTestId("task-row-question-t-1");
  expect(question.querySelector("code")).toHaveTextContent("main");
  expect(question.querySelector("ul, ol, li, p, pre")).toBeNull();
  expect(question).toHaveTextContent(/^Ship main now: ship it hold for v2$/);
  expect(question.textContent).not.toContain("`");
  expect(question.textContent).not.toContain("- ");
  // The chat renderer wraps by default; the closed row must not.
  const root = question.querySelector(".message-markdown");
  expect(root).toHaveClass("whitespace-nowrap");
  expect(root).not.toHaveClass("whitespace-normal");
});

it("renders the open row's question and its listed questions with lists and code", () => {
  render(wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />));
  fireEvent.click(screen.getByTestId("task-row-reply-t-1"));
  const first = screen.getByTestId("task-row-question-t-1");
  expect(first.querySelector("ul")).not.toBeNull();
  expect(Array.from(first.querySelectorAll("li")).map((li) => li.textContent)).toEqual([
    "ship it",
    "hold for v2",
  ]);
  expect(first.querySelector("code")).toHaveTextContent("main");
  expect(first.textContent).not.toContain("`");

  const second = screen.getByTestId("task-ask-question-p-agent:t-second");
  expect(second.tagName).toBe("DIV");
  expect(second.querySelector("ul")).not.toBeNull();
  expect(second.querySelector("em")).toHaveTextContent("colour");
  expect(second.querySelector("code")).toHaveTextContent("green");
  expect(second.textContent).not.toContain("`");
});

it("keeps the options listed under a question when the row opens", () => {
  const ask = subtask(
    "t-pick",
    "I looked at both.\n\nWhich should I ship?\n\n- `main`\n- `v2`\n\nWaiting: release.",
  );
  const task = { ...TASK, waiting_on: ask, waiting_on_all: [ask] };
  render(wrap(<TaskRow task={task} onOpen={() => undefined} context={{ viewerId: ME }} />));
  const closed = screen.getByTestId("task-row-question-t-1");
  expect(closed).toHaveTextContent(/^Which should I ship\? main v2$/);
  fireEvent.click(screen.getByTestId("task-row-reply-t-1"));
  const open = screen.getByTestId("task-row-question-t-1");
  expect(Array.from(open.querySelectorAll("li")).map((li) => li.textContent)).toEqual([
    "main",
    "v2",
  ]);
  expect(open).not.toHaveTextContent("I looked at both");
});

it("keeps a closed row's tables, images and rules as inline text", () => {
  const ask = subtask(
    "t-blocks",
    "Compare ![chart](https://example.com/c.png)\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n---\n\nShip this?",
  );
  const task = { ...TASK, waiting_on: ask, waiting_on_all: [ask] };
  render(wrap(<TaskRow task={task} onOpen={() => undefined} context={{ viewerId: ME }} />));
  const closed = screen.getByTestId("task-row-question-t-1");
  expect(closed.querySelector("table, img, hr, button")).toBeNull();
  expect(closed).toHaveTextContent("chart");
  expect(closed).toHaveTextContent("Ship this?");
});

it("opens a link in the question without opening the task", () => {
  const ask = subtask("t-link", "Read [the notes](https://example.com/notes) and ship?");
  const task = { ...TASK, waiting_on: ask, waiting_on_all: [ask] };
  const onOpen = vi.fn();
  render(wrap(<TaskRow task={task} onOpen={onOpen} context={{ viewerId: ME }} />));
  const question = screen.getByTestId("task-row-question-t-1");
  fireEvent.click(question.querySelector("a")!);
  expect(onOpen).not.toHaveBeenCalled();
  fireEvent.click(question);
  expect(onOpen).toHaveBeenCalled();
});

it("on a narrow list, clamps a closed question to three lines and moves the count to the date", () => {
  render(wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />));
  const root = screen.getByTestId("task-row-question-t-1").querySelector(".message-markdown");
  expect(root).toHaveClass("@max-[640px]:line-clamp-3");
  expect(screen.getByTestId("task-row-more-questions-t-1")).toHaveClass("@max-[640px]:hidden");
  const meta = screen.getByTestId("task-row-more-questions-meta-t-1");
  expect(meta).toHaveTextContent(/^· \+1 more$/);
  expect(meta).toHaveClass("hidden", "@max-[640px]:inline");
  expect(screen.getByTestId("task-row-when-t-1")).toContainElement(meta);

  fireEvent.click(screen.getByTestId("task-row-reply-t-1"));
  expect(screen.queryByTestId("task-row-more-questions-meta-t-1")).toBeNull();
  const open = screen.getByTestId("task-row-question-t-1").querySelector(".message-markdown");
  expect(open).not.toHaveClass("@max-[640px]:line-clamp-3");
});
