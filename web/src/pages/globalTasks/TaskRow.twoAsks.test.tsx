import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import type { GlobalTask, WaitingSubtask } from "@/lib/globalTasksApi";

import { TaskRow } from "./TaskList";

const ME = "me@example.com";

function subtask(ticketId: string, title: string, question: string): WaitingSubtask {
  return {
    project_id: "p-agent",
    ticket_id: ticketId,
    number: null,
    title,
    ask: { reason: "question", question, responders: [ME] },
    needs_human: question,
  };
}

const COLOURS = subtask("t-colours", "Pick the code colours", "Which code colours?");
const SIGN_OFF = subtask("t-sign-off", "Sign off the project", "Approve the project?");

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

it("shows each of a task's two open questions in its own place, once Reply opens them", () => {
  const view = render(
    wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />),
  );
  expect(screen.getByTestId("task-row-question-t-1")).toHaveTextContent(/^Which code colours\?$/);
  expect(screen.getByTestId("task-row-more-questions-t-1")).toHaveTextContent(/^\+1 more$/);
  // Answers stay out of the row until its Reply opens them.
  expect(screen.queryByTestId("answer-t-colours")).toBeNull();
  fireEvent.click(screen.getByTestId("task-row-reply-t-1"));
  const order = () =>
    Array.from(
      screen.getByTestId("global-task-t-1").querySelectorAll('[data-testid^="answer-"]'),
    ).map((answer) => (answer as HTMLElement).dataset.testid);
  expect(order()).toEqual(["answer-t-colours", "answer-t-sign-off"]);
  // The first question stays the row's line, shown once; "+1 more" gives way to the list.
  expect(screen.getByTestId("task-row-question-t-1")).toHaveTextContent(/^Which code colours\?$/);
  expect(screen.queryByTestId("task-ask-question-p-agent:t-colours")).toBeNull();
  expect(screen.queryByTestId("task-row-more-questions-t-1")).toBeNull();
  expect(screen.getByTestId("task-ask-question-p-agent:t-sign-off")).toHaveTextContent(
    "Approve the project?",
  );
  // Each listed question reads like the closed row's question, not like muted update text.
  expect(screen.getByTestId("task-ask-question-p-agent:t-sign-off")).toHaveClass(
    "text-ui",
    "text-foreground",
  );
  // A refresh that names the other sub-task first moves nothing.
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

it("keeps the closed row on the same question across refreshes", () => {
  const view = render(
    wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />),
  );
  const line = () => screen.getByTestId("task-row-question-t-1").textContent?.trim();
  expect(line()).toBe("Which code colours?");
  // The server lists open sub-task asks in the task's own order; a refresh may still name
  // the other sub-task in the older single field, or bring a new update. The line never flips.
  for (const [waitingOn, update] of [
    [SIGN_OFF, "Asked for the sign-off"],
    [COLOURS, "Asked about the colours"],
    [SIGN_OFF, ""],
  ] as const) {
    view.rerender(
      wrap(
        <TaskRow
          task={{ ...TASK, waiting_on: waitingOn, latest_update: update }}
          onOpen={() => undefined}
          context={{ viewerId: ME }}
        />,
      ),
    );
    expect(line()).toBe("Which code colours?");
    expect(screen.getByTestId("task-row-more-questions-t-1")).toHaveTextContent(/^\+1 more$/);
  }
});

it("sends a reply to its own question, live, as the other comes and goes", async () => {
  const sent: { url: string; body: string }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    sent.push({ url: String(input), body: String(init?.body ?? "") });
    return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
  });
  const view = render(
    wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />),
  );
  fireEvent.click(screen.getByTestId("task-row-reply-t-1"));
  const signOff = screen.getByTestId("answer-t-sign-off");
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
            subtask("t-colours", "Pick the code colours", "Dark or light?"),
            { ...SIGN_OFF, ask: { ...SIGN_OFF.ask!, question: "Could you approve it now?" } },
          ],
        }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  const open = screen.getByTestId("answer-t-sign-off");
  // The open reply shows the live question, says it changed, and keeps the typed answer.
  expect(screen.getByTestId("task-ask-question-p-agent:t-sign-off")).toHaveTextContent(
    "Could you approve it now?",
  );
  expect(screen.getByTestId("task-ask-question-changed-p-agent:t-sign-off")).toHaveTextContent(
    "This question changed while you had it open.",
  );
  expect(screen.queryByTestId("task-ask-question-changed-p-agent:t-colours")).toBeNull();
  expect(within(open).getByRole("textbox")).toHaveValue("Yes, ship it");
  fireEvent.submit(within(open).getByRole("textbox").closest("form")!);
  await waitFor(() => expect(sent.length).toBeGreaterThan(0));
  expect(sent.every((call) => call.url.includes("t-sign-off"))).toBe(true);
  expect(sent.some((call) => call.url.includes("t-colours"))).toBe(false);
});

it("shows a task with one question on its row, with Reply", () => {
  render(
    wrap(
      <TaskRow
        task={{ ...TASK, waiting_on_all: [COLOURS] }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  expect(screen.getByTestId("task-row-question-t-1")).toHaveTextContent(/^Which code colours\?$/);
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
  expect(screen.getByTestId("task-row-question-t-1")).toHaveTextContent(/^Which code colours\?$/);
  fireEvent.click(screen.getByTestId("task-row-reply-t-1"));
  expect(screen.queryByTestId("answer-t-1")).toBeNull();
  expect(screen.getByTestId("answer-t-colours")).toBeInTheDocument();
});

it("shows the question left on the row while Reply is open, and says when it's reworded", () => {
  const view = render(
    wrap(<TaskRow task={TASK} onOpen={() => undefined} context={{ viewerId: ME }} />),
  );
  fireEvent.click(screen.getByTestId("task-row-reply-t-1"));
  const signOff = screen.getByTestId("answer-t-sign-off");
  fireEvent.change(within(signOff).getByRole("textbox"), { target: { value: "Yes" } });
  const reworded = {
    ...SIGN_OFF,
    ask: { ...SIGN_OFF.ask!, question: "Could you approve it now?" },
  };
  // The colours question is answered elsewhere: the row shows the one that is left.
  view.rerender(
    wrap(
      <TaskRow
        task={{ ...TASK, waiting_on: SIGN_OFF, waiting_on_all: [SIGN_OFF] }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  expect(screen.getByTestId("task-row-question-t-1")).toHaveTextContent(/^Approve the project\?$/);
  expect(screen.queryByTestId("task-ask-question-changed-p-agent:t-sign-off")).toBeNull();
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
  expect(screen.getByTestId("task-row-question-t-1")).toHaveTextContent(
    /^Could you approve it now\?$/,
  );
  expect(screen.getByTestId("task-ask-question-changed-p-agent:t-sign-off")).toBeInTheDocument();
  expect(within(screen.getByTestId("answer-t-sign-off")).getByRole("textbox")).toHaveValue("Yes");
  // Closing Reply clears the notice; reopening starts from the current wording.
  fireEvent.click(screen.getByTestId("task-row-reply-t-1"));
  fireEvent.click(screen.getByTestId("task-row-reply-t-1"));
  expect(screen.queryByTestId("task-ask-question-changed-p-agent:t-sign-off")).toBeNull();
});

it("marks its questions to wrap a long unbroken token, and its buttons for the phone hit area", () => {
  const sha = "0123456789abcdef0123456789abcdef01234567";
  const long = subtask("t-long", "Check the fix", `Has ${sha} reached the app yet?`);
  render(
    wrap(
      <TaskRow
        task={{ ...TASK, waiting_on: COLOURS, waiting_on_all: [COLOURS, long] }}
        onOpen={() => undefined}
        context={{ viewerId: ME }}
      />,
    ),
  );
  // A phone wraps the row's question instead of running it past the screen's edge.
  expect(screen.getByTestId("task-row-question-t-1")).toHaveClass("@max-[640px]:wrap-anywhere");
  const reply = screen.getByTestId("task-row-reply-t-1");
  // Drawn at the desktop size on a phone, with an invisible 44px hit area around it.
  expect(reply).toHaveClass("mobile-hit-area");
  expect(reply).not.toHaveClass("mobile-touch-target");
  fireEvent.click(reply);
  expect(screen.getByTestId("task-row-question-t-1")).toHaveClass("wrap-anywhere");
  expect(screen.getByTestId("task-ask-question-p-agent:t-long")).toHaveClass("wrap-anywhere");
  for (const send of screen.getAllByRole("button", { name: "Send" }))
    expect(send).toHaveClass("mobile-hit-area");
});
