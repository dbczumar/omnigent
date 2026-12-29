import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { GlobalTask, WaitingMilestone } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";

const ME = "me@example.com";

function milestone(ticketId: string, title: string, question: string): WaitingMilestone {
  return {
    project_id: "p-agent",
    ticket_id: ticketId,
    number: null,
    title,
    ask: { reason: "question", question, responders: [ME] },
    needs_human: question,
  };
}

const COLOURS = milestone("t-colours", "Pick the code colours", "Which code colours?");
const SIGN_OFF = milestone("t-sign-off", "Sign off the project", "Approve the project?");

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
  waiting_on: COLOURS,
  waiting_on_all: [COLOURS, SIGN_OFF],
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

it("shows each of a task's two open questions in its own place", () => {
  const view = render(
    wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />),
  );
  expect(screen.getByTestId("task-row-subtitle-t-1")).toHaveTextContent(/^2 questions$/);
  const order = () =>
    Array.from(
      screen.getByTestId("global-task-t-1").querySelectorAll('[data-testid^="answer-"]'),
    ).map((answer) => (answer as HTMLElement).dataset.testid);
  expect(order()).toEqual(["answer-t-colours", "answer-t-sign-off"]);
  expect(screen.getByTestId("task-ask-question-p-agent:t-colours")).toHaveTextContent(
    "Which code colours?",
  );
  expect(screen.getByTestId("task-ask-question-p-agent:t-sign-off")).toHaveTextContent(
    "Approve the project?",
  );
  // A refresh that names the other milestone first moves nothing.
  view.rerender(
    wrap(
      <TaskRow
        task={{ ...TASK, waiting_on: SIGN_OFF }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  expect(order()).toEqual(["answer-t-colours", "answer-t-sign-off"]);
});

it("sends a reply to the question it was opened on, as the other comes and goes", async () => {
  const sent: { url: string; body: string }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    sent.push({ url: String(input), body: String(init?.body ?? "") });
    return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const view = render(
    wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />),
  );
  const signOff = screen.getByTestId("answer-t-sign-off");
  fireEvent.click(within(signOff).getByRole("button", { name: "Reply" }));
  fireEvent.change(within(signOff).getByRole("textbox"), { target: { value: "Yes, ship it" } });
  // The colours question is answered elsewhere, then a new one is asked on it.
  view.rerender(
    wrap(
      <TaskRow
        task={{ ...TASK, waiting_on: SIGN_OFF, waiting_on_all: [SIGN_OFF] }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  view.rerender(
    wrap(
      <TaskRow
        task={{
          ...TASK,
          waiting_on_all: [
            milestone("t-colours", "Pick the code colours", "Dark or light?"),
            { ...SIGN_OFF, ask: { ...SIGN_OFF.ask!, question: "Could you approve it now?" } },
          ],
        }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  const open = screen.getByTestId("answer-t-sign-off");
  // The text above an open reply holds still, and the typed answer stays with it.
  expect(screen.getByTestId("task-ask-question-p-agent:t-sign-off")).toHaveTextContent(
    "Approve the project?",
  );
  expect(within(open).getByRole("textbox")).toHaveValue("Yes, ship it");
  fireEvent.submit(within(open).getByRole("textbox").closest("form")!);
  await waitFor(() => expect(sent.length).toBeGreaterThan(0));
  expect(sent.every((call) => call.url.includes("t-sign-off"))).toBe(true);
  expect(sent.some((call) => call.url.includes("t-colours"))).toBe(false);
});

it("keeps a task with one question on its row's gray line", () => {
  render(
    wrap(
      <TaskRow
        task={{ ...TASK, waiting_on_all: [COLOURS] }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  expect(screen.getByTestId("task-row-subtitle-t-1")).toHaveTextContent(/^Which code colours\?$/);
  expect(screen.queryByTestId("task-ask-question-p-agent:t-colours")).toBeNull();
});

it("leaves out the task's own question when it's someone else's to answer", () => {
  render(
    wrap(
      <TaskRow
        task={{
          ...TASK,
          ask: {
            reason: "question",
            question: "Which repo, Bob?",
            responders: ["bob@example.com"],
          },
          ask_needs_you: false,
          waiting_on_all: [COLOURS],
        }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  expect(screen.getByTestId("task-row-subtitle-t-1")).toHaveTextContent(/^Which code colours\?$/);
  expect(screen.queryByTestId("answer-t-1")).toBeNull();
  expect(screen.getByTestId("answer-t-colours")).toBeInTheDocument();
});

it("holds an open reply's question when the other question leaves", () => {
  const view = render(
    wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />),
  );
  const signOff = screen.getByTestId("answer-t-sign-off");
  fireEvent.click(within(signOff).getByRole("button", { name: "Reply" }));
  fireEvent.change(within(signOff).getByRole("textbox"), { target: { value: "Yes" } });
  const reworded = {
    ...SIGN_OFF,
    ask: { ...SIGN_OFF.ask!, question: "Could you approve it now?" },
  };
  // The colours question is answered elsewhere: one question is left, on the gray line.
  view.rerender(
    wrap(
      <TaskRow
        task={{ ...TASK, waiting_on: SIGN_OFF, waiting_on_all: [SIGN_OFF] }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  expect(screen.getByTestId("task-row-subtitle-t-1")).toHaveTextContent(/^Approve the project\?$/);
  // A refresh rewords it while the reply is still open.
  view.rerender(
    wrap(
      <TaskRow
        task={{ ...TASK, waiting_on: reworded, waiting_on_all: [reworded] }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  expect(screen.getByTestId("task-row-subtitle-t-1")).toHaveTextContent(/^Approve the project\?$/);
  expect(within(screen.getByTestId("answer-t-sign-off")).getByRole("textbox")).toHaveValue("Yes");
});
