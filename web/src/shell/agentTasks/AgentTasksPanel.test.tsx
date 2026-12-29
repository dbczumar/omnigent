import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";
import { authenticatedFetch } from "@/lib/identity";
import { getFocusedTask, resetTaskFocusForTesting } from "@/store/taskFocus";
import { AgentTasksPanel, agentTaskFilters, splitAgentTasks } from "./AgentTasksPanel";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));
vi.mock("@/hooks/useViewerId", () => ({ useViewerId: () => "me@example.com" }));
// The detail reads a ticket's full record from other endpoints and has its own tests; here it
// only needs to say which task the panel opened and offer the way back.
vi.mock("./TaskDetail", () => ({
  TaskDetail: ({ ticketId, onBack }: { ticketId: string; onBack: () => void }) => (
    <div data-testid="task-detail">
      Detail of {ticketId}
      <button type="button" onClick={onBack}>
        Tasks
      </button>
    </div>
  ),
}));

const fetchMock = vi.mocked(authenticatedFetch);
const now = Math.floor(Date.now() / 1000);

function task(overrides: Partial<GlobalTask>): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-agent",
    project_name: "Omni",
    title: "Task",
    latest_update: "",
    stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: "me@example.com",
    owner_id: null,
    agent: null,
    target_date: null,
    created_at: now - 100,
    updated_at: now - 10,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    stuck: false,
    ...overrides,
  };
}

const board: GlobalTask[] = [
  task({
    id: "t-work",
    title: "Timer wake-ups are never lost",
    latest_update: "Both PRs in review.",
  }),
  task({
    id: "t-later",
    number: 2,
    title: "Pick a date for the review sync",
    needs_you: true,
    needs_human: "Pick a date",
    ask: {
      reason: "question",
      question: "Pick a date for the review sync",
      responders: ["me"],
      options: ["Monday", "Tuesday"],
    },
    created_at: now - 50,
  }),
  task({
    id: "t-merge",
    number: 3,
    title: "Session export works for large transcripts",
    target_date: "2026-12-29",
    needs_you: true,
    needs_human: "OK to merge PR #123?",
    ask: { reason: "question", question: "OK to merge PR #123?", responders: ["me"] },
  }),
  task({
    id: "t-stuck",
    number: 4,
    title: "Long sessions can finish",
    stuck: true,
    updated_at: now - 3 * 24 * 3600,
  }),
];

function spendBody(overrides: Record<string, unknown> = {}) {
  return {
    object: "omni_agent.spend",
    agent_id: "p-agent",
    unit: "micro_usd",
    month: "2026-12",
    tracked: true,
    spent_micros: 312_000_000,
    approximation_reasons: [],
    limit_micros: 500_000_000,
    remaining_micros: 188_000_000,
    over_limit: false,
    tasks: { status: "ready", days: 90, as_of: now, by_task: { "t-own": 4_500_000 } },
    ...overrides,
  };
}

function renderPanel(
  rows: GlobalTask[] | ((filter: string | null) => GlobalTask[]) = board,
  conversationId: string | null = "conv_1",
  spend?: object,
  agent: Record<string, unknown> = {},
) {
  fetchMock.mockImplementation(async (path, init) => {
    const url = String(path);
    if (url === "/v1/omni-agents/p-agent/spend") {
      // Anyone but the owner and Managers gets no spend.
      return spend
        ? new Response(JSON.stringify(spend), { status: 200 })
        : new Response(JSON.stringify({ detail: "Not found" }), { status: 404 });
    }
    if (url === "/v1/omni-agents") {
      return new Response(
        JSON.stringify({
          data: [{ id: "p-agent", project_id: "p-agent", name: "Omni", ...agent }],
        }),
        { status: 200 },
      );
    }
    if (url.startsWith("/v1/factory/tasks?")) {
      const filter = new URLSearchParams(url.split("?")[1]).get("filter");
      const data = typeof rows === "function" ? rows(filter) : rows;
      return new Response(JSON.stringify({ data, projects: [], truncated: false }), {
        status: 200,
      });
    }
    if (url.startsWith("/v1/sessions?")) {
      const project = new URLSearchParams(url.split("?")[1]).get("project");
      const data = project === "Omni" ? agentSessions.map((entry) => entry.row) : [];
      return new Response(JSON.stringify({ data, has_more: false }), { status: 200 });
    }
    const snapshot = agentSessions.find((entry) => url === `/v1/sessions/${entry.row.id}`);
    if (snapshot) {
      return new Response(
        JSON.stringify({
          id: snapshot.row.id,
          status: "waiting",
          labels: {},
          items: [],
          pending_elicitations: snapshot.pending,
        }),
        { status: 200 },
      );
    }
    if (init?.method === "POST") return new Response("{}", { status: 200 });
    throw new Error(`unexpected ${url}`);
  });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <AgentTasksPanel projectId="p-agent" conversationId={conversationId} />
        <Location />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function Location() {
  return <output aria-label="Location">{useLocation().pathname}</output>;
}

// The agent's own sessions, each with the prompts its snapshot lists as waiting.
let agentSessions: { row: Record<string, unknown>; pending: unknown[] }[] = [];

afterEach(() => {
  agentSessions = [];
  fetchMock.mockReset();
  resetTaskFocusForTesting();
});

describe("splitAgentTasks", () => {
  it("orders what's waiting by target date, then age", () => {
    const { waiting, open } = splitAgentTasks(board);
    expect(waiting.map((t) => t.id)).toEqual(["t-merge", "t-later"]);
    expect(open[0].id).toBe("t-merge");
  });
});

describe("AgentTasksPanel", () => {
  it("lists a tool approval in the agent's own session under Waiting on you", async () => {
    agentSessions = [
      {
        row: {
          id: "conv_worker",
          title: "Release notes",
          created_at: now - 60,
          updated_at: now - 5,
          project_id: "p-agent",
          pending_elicitations_count: 1,
          pending_elicitations_revision: 1,
          permission_level: 3,
        },
        pending: [
          {
            elicitation_id: "eli_write",
            params: {
              message: "Write test_release_notes.py?",
              mode: "form",
              requested_schema: {},
            },
          },
        ],
      },
    ];
    renderPanel([task({ id: "t-work", title: "Timer wake-ups are never lost" })]);
    const waiting = await screen.findByTestId("agent-tasks-waiting");
    expect(within(waiting).getByText("Write test_release_notes.py?")).toBeInTheDocument();
    expect(within(waiting).getByText("1")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-tasks-empty")).toBeNull();
  });

  it("lists Waiting on you and its tasks Urgent first, marking Urgent red", async () => {
    const ask = { reason: "question", question: "Go ahead?" };
    renderPanel([
      task({ id: "t-low", title: "Low work", priority: "low" }),
      task({ id: "t-urgent", title: "Urgent work", priority: "urgent" }),
      task({ id: "t-plain", title: "Plain work" }),
      task({ id: "w-high", title: "High ask", priority: "high", needs_you: true, ask }),
      task({ id: "w-urgent", title: "Urgent ask", priority: "urgent", needs_you: true, ask }),
    ]);
    const waiting = await screen.findByTestId("agent-tasks-waiting");
    const ids = (root: HTMLElement, prefix: string) =>
      [...root.querySelectorAll<HTMLElement>(`[data-testid^="${prefix}"]`)].map((row) =>
        row.dataset.testid?.slice(prefix.length),
      );
    expect(ids(waiting, "agent-task-waiting-")).toEqual(["w-urgent", "w-high"]);
    expect(ids(screen.getByTestId("agent-tasks-open"), "agent-task-t-")).toEqual([
      "urgent",
      "low",
      "plain",
    ]);
    expect(
      within(screen.getByTestId("agent-task-waiting-w-urgent")).getByTestId("urgent-mark"),
    ).toBeInTheDocument();
    expect(
      within(screen.getByTestId("agent-task-t-urgent")).getByTestId("urgent-mark"),
    ).toHaveTextContent("Urgent");
    // The Urgent question's card, its row among the tasks, and the Urgent task.
    expect(screen.getAllByTestId("urgent-mark")).toHaveLength(3);
  });

  it("shows the month's spend against the limit and each of the agent's tasks' cost", async () => {
    renderPanel(
      [
        task({ id: "t-own", title: "Answer the release question" }),
        task({ id: "t-new", number: 2, title: "Just recorded" }),
        task({
          id: "t-handed",
          number: 7,
          project_id: "p-deploys",
          project_name: "Deploys",
          title: "Deploy the spring release",
          via: "Deploys",
        }),
      ],
      "conv_1",
      spendBody(),
    );
    expect(await screen.findByTestId("agent-spend")).toHaveTextContent("$312 of $500 this month");
    expect(screen.getByTestId("agent-task-cost-t-own")).toHaveTextContent("$4.50");
    // A ticket with no cost of its own, like one working on another task, shows none.
    expect(screen.queryByTestId("agent-task-cost-t-new")).not.toBeInTheDocument();
    // A task handed to another agent is that agent's cost, not this one's.
    expect(screen.queryByTestId("agent-task-cost-t-handed")).not.toBeInTheDocument();
  });

  it("shows spend with no limit, and no task costs before they're calculated", async () => {
    renderPanel(
      [task({ id: "t-own", title: "Answer the release question" })],
      "conv_1",
      spendBody({
        limit_micros: null,
        remaining_micros: null,
        tasks: { status: "not_calculated", days: 90, as_of: null, by_task: {} },
      }),
    );
    expect(await screen.findByTestId("agent-spend")).toHaveTextContent("$312 this month");
    expect(screen.queryByTestId("agent-task-cost-t-own")).not.toBeInTheDocument();
  });

  it("lists what other agents paid for a task's work, by the agent that paid", async () => {
    renderPanel(
      [
        task({ id: "t-own", title: "Answer the release question" }),
        task({ id: "t-handed-off", number: 3, title: "Fix the flaky login test" }),
      ],
      "conv_1",
      spendBody({
        tasks: {
          status: "ready",
          days: 90,
          as_of: now,
          by_task: { "t-own": 4_500_000 },
          via: {
            "t-own": [{ agent_id: "p-prs", agent_name: "Authoring PRs", micros: 2_500_000 }],
            "t-handed-off": [{ agent_id: "p-prs", agent_name: "Authoring PRs", micros: null }],
          },
        },
      }),
    );
    expect(await screen.findByTestId("agent-task-cost-t-own")).toHaveTextContent(
      "$4.50 · $2.50 by Authoring PRs",
    );
    // A task whose work is all on another agent shows only what that agent paid.
    expect(screen.getByTestId("agent-task-cost-t-handed-off")).toHaveTextContent(
      "cost pending by Authoring PRs",
    );
    // The month is this agent's own spend; what others paid isn't in it.
    expect(screen.getByTestId("agent-spend")).toHaveTextContent("$312 of $500 this month");
  });

  it("shows no spend to someone who can't see it", async () => {
    renderPanel([task({ id: "t-own", title: "Answer the release question" })]);
    await screen.findByTestId("agent-task-t-own");
    await waitFor(() =>
      expect(fetchMock.mock.calls.map((call) => String(call[0]))).toContain(
        "/v1/omni-agents/p-agent/spend",
      ),
    );
    expect(screen.queryByTestId("agent-spend")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-task-cost-t-own")).not.toBeInTheDocument();
  });

  it("wraps a long title to two lines on a phone, as the Tasks page does", async () => {
    renderPanel([task({ id: "t-long", title: "Move the nightly export onto the new scheduler" })]);
    const title = await screen.findByTestId("agent-task-title-t-long");
    expect(title).toHaveClass("line-clamp-2", "break-words", "md:truncate");
    expect(title).not.toHaveClass("truncate");
  });

  it("shows Paused · budget on tasks its agent's monthly limit holds back", async () => {
    renderPanel([
      task({ id: "t-paused", title: "Ship the spring release", paused: "budget" }),
      task({ id: "t-done", title: "Cut the branch", state: "done", paused: null }),
    ]);
    const paused = await screen.findByTestId("agent-task-t-paused");
    expect(within(paused).getByText("Paused · budget")).toBeInTheDocument();
    expect(within(paused).queryByText("Build")).not.toBeInTheDocument();
  });

  it("marks a task an agent it made is doing with that agent's name", async () => {
    renderPanel([
      task({ id: "t-own", title: "Answer the release question" }),
      task({
        id: "t-handed",
        number: 7,
        project_id: "p-deploys",
        project_name: "Deploys",
        title: "Deploy the spring release",
        via: "Deploys",
      }),
    ]);
    const handed = await screen.findByTestId("agent-task-t-handed");
    expect(handed).toHaveTextContent("via Deploys");
    expect(screen.getByTestId("agent-task-t-own")).not.toHaveTextContent("via");
    expect(within(screen.getByTestId("agent-tasks-open")).getByText("2 open")).toBeInTheDocument();
  });

  it("links a task realized through a project to that project's page, not the task", async () => {
    renderPanel([
      task({ id: "t-own", title: "Answer the release question" }),
      task({
        id: "t-big",
        number: 8,
        title: "Move the team to the new build",
        task_project: { id: "p-build", name: "New build" },
      }),
    ]);
    const row = await screen.findByTestId("agent-task-t-big");
    const link = within(row).getByRole("button", { name: "Open project New build" });
    expect(link).toHaveTextContent("▦ Project · Open →");
    expect(screen.getByTestId("agent-task-t-own")).not.toHaveTextContent("Project");
    await userEvent.click(link);
    expect(screen.getByLabelText("Location")).toHaveTextContent("/projects/New%20build");
    // The project link doesn't also open the task in the panel.
    expect(screen.queryByTestId("task-detail")).toBeNull();
    expect(getFocusedTask("conv_1")).toBeNull();
  });

  it("reads only the agent's board and lists Waiting on you above its tasks", async () => {
    renderPanel();
    const waiting = await screen.findByTestId("agent-tasks-waiting");
    const tasksCalls = fetchMock.mock.calls.filter(([path]) =>
      String(path).startsWith("/v1/factory/tasks"),
    );
    expect(tasksCalls.map(([path]) => path)).toEqual([
      "/v1/factory/tasks?done_days=7&project=p-agent&filter=mine",
    ]);
    const cards = within(waiting).getAllByRole("button", { name: /OK to merge|Pick a date/ });
    expect(cards[0]).toHaveTextContent("OK to merge PR #123?");
    expect(within(waiting).getByText("Waiting on you")).toBeInTheDocument();
    const tasks = screen.getByTestId("agent-tasks-open");
    expect(within(tasks).getByText("Both PRs in review.")).toBeInTheDocument();
    expect(within(tasks).getByText("4 open")).toBeInTheDocument();
    expect(within(tasks).getByText("Stuck 3d")).toBeInTheDocument();
  });

  it("says why a task was flagged Stuck instead of how long it's been quiet", async () => {
    renderPanel([
      task({
        id: "t-handed",
        number: 7,
        title: "Fix the flaky export test",
        stuck: true,
        stuck_reason: "its thread has no machine to run on",
      }),
    ]);
    const handed = await screen.findByTestId("agent-task-stuck-t-handed");
    expect(handed).toHaveTextContent("Stuck: its thread has no machine to run on");
    expect(screen.getByTestId("agent-task-t-handed")).not.toHaveTextContent(/Stuck \d+d/);
  });

  it("shows who a handed-off task went to and whether it has started", async () => {
    const handOff = { agent: "Builder", session_id: "s-1", since: 0, stalled: false };
    renderPanel([
      task({
        id: "t-waiting",
        number: 8,
        title: "Draft the release notes",
        hand_off: { ...handOff, started: false },
      }),
      task({
        id: "t-started",
        number: 9,
        title: "Fix the flaky export test",
        hand_off: { ...handOff, started: true },
      }),
      task({
        id: "t-stalled",
        number: 10,
        title: "Renew the certificate",
        stuck: true,
        stuck_reason: "Builder hasn't started it after 6 min",
        hand_off: { ...handOff, started: false, stalled: true },
      }),
    ]);
    expect(await screen.findByTestId("agent-task-hand-off-t-waiting")).toHaveTextContent(
      "Handed to Builder · waiting to start",
    );
    expect(screen.getByTestId("agent-task-hand-off-t-started")).toHaveTextContent(
      "Handed to Builder · started",
    );
    expect(screen.getByTestId("agent-task-stuck-t-stalled")).toHaveTextContent(
      "Stuck: Builder hasn't started it after 6 min",
    );
    expect(screen.queryByTestId("agent-task-hand-off-t-work")).toBeNull();
  });

  it("labels each task with its state, not its board stage", async () => {
    renderPanel([
      ...board,
      task({
        id: "t-done",
        number: 5,
        title: "Shipped",
        state: "done",
        stage: { id: "done", name: "Released", is_complete: true, outcome: "done" },
      }),
      task({
        id: "t-open",
        number: 6,
        title: "Draft the sharing note",
        stage: { id: "open", name: "To do", is_complete: false, outcome: null },
      }),
      task({
        id: "t-waiting",
        number: 7,
        title: "Nobody has picked this up",
        stage: { id: "open", name: "To do", is_complete: false, outcome: null },
        started: false,
      }),
    ]);
    const work = await screen.findByTestId("agent-task-t-work");
    expect(work).toHaveTextContent("In progress");
    expect(work).not.toHaveTextContent("Build");
    expect(screen.getByTestId("agent-task-t-merge")).toHaveTextContent("Waiting on you");
    const stuck = screen.getByTestId("agent-task-t-stuck");
    expect(stuck).toHaveTextContent("In progress");
    expect(stuck).toHaveTextContent("Stuck 3d");
    const done = await screen.findByTestId("agent-task-t-done");
    expect(done).toHaveTextContent("Done");
    expect(done).not.toHaveTextContent("Released");
    // An older server doesn't say whether a task has started, so it reads as in progress.
    const open = screen.getByTestId("agent-task-t-open");
    expect(open).toHaveTextContent("In progress");
    expect(open).not.toHaveTextContent("To do");
    // A task nobody has picked up says so rather than claiming work is under way.
    const waiting = screen.getByTestId("agent-task-t-waiting");
    expect(waiting).toHaveTextContent("Not started");
    expect(waiting).not.toHaveTextContent("In progress");
  });

  it("asks the person to give Omni its first task when its board is empty", async () => {
    renderPanel([], "conv_1", undefined, { builtin: "omni" });
    const empty = await screen.findByTestId("agent-tasks-empty");
    await waitFor(() => expect(empty).toHaveTextContent("Nothing yet."));
    expect(empty).not.toHaveTextContent("No tasks yet");
    expect(empty).toHaveTextContent("Ask Omni for something and it shows up here.");
    expect(screen.queryByTestId("agent-tasks-open")).toBeNull();
  });

  it("shows a question addressed to the viewer as a sentence, not an @address", async () => {
    const question = "@me@example.com Which color should @me@example.com pick?";
    renderPanel([
      task({
        id: "t-color",
        title: "Pick the demo color",
        latest_update: question,
        needs_you: true,
        needs_human: question,
        ask: { reason: "question", question, responders: ["me@example.com"] },
      }),
      task({ id: "t-row", title: "Ship the demo", latest_update: "@me@example.com approved it." }),
    ]);
    const card = await screen.findByTestId("agent-task-waiting-t-color");
    expect(card).toHaveTextContent("Which color should you pick?");
    expect(card).not.toHaveTextContent("@me@example.com");
    // A status line's leading mention is who did something, not who's asked.
    const row = screen.getByTestId("agent-task-t-row");
    expect(row).toHaveTextContent("You approved it.");
    expect(row).not.toHaveTextContent("@me@example.com");
  });

  it("answers a question in place by commenting on its ticket", async () => {
    renderPanel();
    const card = await screen.findByTestId("agent-task-waiting-t-merge");
    await userEvent.click(within(card).getByRole("button", { name: "Reply" }));
    await userEvent.type(
      within(card).getByLabelText("Reply to Session export works for large transcripts"),
      "Merge it",
    );
    await userEvent.click(within(card).getByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([path, init]) =>
            path === "/v1/projects/p-agent/tickets/t-merge/comments" &&
            init?.method === "POST" &&
            JSON.parse(String(init.body)).text === "Merge it",
        ),
      ).toBe(true),
    );
  });

  it("lists a task stopped on a permission prompt under Waiting on you, naming it", async () => {
    renderPanel([
      task({
        id: "t-gated",
        title: "Move the buttons",
        needs_you: true,
        approval: { session_id: "c-worker", action: "approve git checkout" },
      }),
    ]);
    const card = await screen.findByTestId("agent-task-waiting-t-gated");
    expect(within(card).getByText("Waiting on you · approve git checkout")).toBeInTheDocument();
    await userEvent.click(within(card).getByRole("button", { name: "Review" }));
    expect(screen.getByLabelText("Location")).toHaveTextContent("/c/c-worker");
  });

  it("answers a question with choices by picking one, never offering Approve", async () => {
    renderPanel();
    const card = await screen.findByTestId("agent-task-waiting-t-later");
    expect(within(card).queryByRole("button", { name: "Approve" })).toBeNull();
    expect(within(card).queryByRole("button", { name: "Hold" })).toBeNull();
    await userEvent.click(within(card).getByRole("button", { name: "Tuesday" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([path, init]) =>
            path === "/v1/projects/p-agent/tickets/t-later/comments" &&
            init?.method === "POST" &&
            JSON.parse(String(init.body)).text === "Tuesday",
        ),
      ).toBe(true),
    );
  });

  it("opens a task in the panel and focuses the chat on it, staying in the chat", async () => {
    renderPanel();
    await userEvent.click(await screen.findByTestId("agent-task-t-work"));
    expect(screen.getByTestId("task-detail")).toHaveTextContent("Detail of t-work");
    expect(screen.queryByTestId("agent-tasks-open")).toBeNull();
    expect(screen.getByLabelText("Location")).toHaveTextContent(/^\/$/);
    expect(getFocusedTask("conv_1")).toEqual({
      projectId: "p-agent",
      ticketId: "t-work",
      number: 1,
      title: "Timer wake-ups are never lost",
    });
    // Back to the list; the chat stays focused on the task.
    await userEvent.click(screen.getByRole("button", { name: "Tasks" }));
    expect(await screen.findByTestId("agent-tasks-open")).toBeInTheDocument();
    expect(getFocusedTask("conv_1")?.ticketId).toBe("t-work");
  });

  it("opens a waiting question's task the same way", async () => {
    renderPanel();
    const card = await screen.findByTestId("agent-task-waiting-t-later");
    await userEvent.click(within(card).getAllByText("Pick a date for the review sync")[0]!);
    expect(screen.getByTestId("task-detail")).toHaveTextContent("Detail of t-later");
    expect(getFocusedTask("conv_1")?.ticketId).toBe("t-later");
  });

  it("without a chat, opens the task on its board", async () => {
    renderPanel(board, null);
    await userEvent.click(await screen.findByTestId("agent-task-t-work"));
    expect(screen.getByLabelText("Location")).toHaveTextContent("/projects/p-agent/T-1");
  });

  it("shows a task's milestone count and answers a milestone's question on that milestone", async () => {
    renderPanel([
      task({
        id: "t-launch",
        title: "Launch the export",
        needs_you: true,
        progress: { done: 1, total: 3, state: "waiting" },
        waiting_on: {
          project_id: "p-internal",
          ticket_id: "t-released",
          number: 9,
          title: "Released",
          ask: { reason: "question", question: "Ship on Friday?", responders: ["me"] },
          needs_human: "Ship on Friday?",
        },
      }),
    ]);
    const card = await screen.findByTestId("agent-task-waiting-t-launch");
    expect(card).toHaveTextContent("Ship on Friday?");
    expect(card).toHaveTextContent("on “Released”");
    expect(screen.getByTestId("agent-task-progress-t-launch")).toHaveTextContent("1/3 done");
    await userEvent.click(within(card).getByRole("button", { name: "Reply" }));
    await userEvent.type(within(card).getByLabelText("Reply to Launch the export"), "Yes");
    await userEvent.click(within(card).getByRole("button", { name: "Send" }));
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(
          ([path, init]) =>
            path === "/v1/projects/p-internal/tickets/t-released/comments" &&
            init?.method === "POST",
        ),
      ).toBe(true),
    );
  });
  it("lists only the viewer's requests by default, and others' under All with who asked", async () => {
    const theirs = task({
      id: "t-theirs",
      title: "Their request",
      requested_by: "sam.lee@example.com",
    });
    const mine = task({ id: "t-mine", title: "My request" });
    renderPanel((filter) => (filter === "all" ? [mine, theirs] : [mine]), "conv_1", undefined, {
      access: "manager",
    });
    const user = userEvent.setup();
    expect(await screen.findByTestId("agent-task-t-mine")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-task-t-theirs")).not.toBeInTheDocument();
    expect(screen.getByTestId("agent-task-filter-mine")).toHaveAttribute("aria-pressed", "true");
    // Each tab is a 44px tap target on a phone.
    expect(screen.getByTestId("agent-task-filter-mine")).toHaveClass("min-h-11", "md:min-h-0");
    expect(screen.queryByTestId("agent-task-requester-t-mine")).not.toBeInTheDocument();

    await user.click(screen.getByTestId("agent-task-filter-all"));
    expect(await screen.findByTestId("agent-task-t-theirs")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/factory/tasks?done_days=7&project=p-agent&filter=all",
      expect.anything(),
    );
    expect(screen.getByTestId("agent-task-requester-t-theirs")).toHaveTextContent(
      "requested by Sam Lee",
    );
    expect(screen.getByTestId("agent-task-requester-t-mine")).toHaveTextContent("requested by you");
  });

  it("lists milestones from the viewer's projects under From my projects", async () => {
    const step = task({ id: "t-step", title: "A milestone", requested_by: "sam@example.com" });
    renderPanel((filter) => (filter === "projects" ? [step] : []), "conv_1", undefined, {
      access: "editor",
    });
    const user = userEvent.setup();
    expect(await screen.findByText("No tasks yet")).toBeInTheDocument();
    await user.click(screen.getByTestId("agent-task-filter-projects"));
    expect(await screen.findByTestId("agent-task-t-step")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-task-requester-t-step")).not.toBeInTheDocument();
  });

  it("offers All only to the owner and Managers, and Omni no filters", () => {
    const agent = { id: "a", project_id: "a", name: "Docs", builtin: null } as const;
    const names = (access: string, builtin: string | null = null) =>
      agentTaskFilters({ ...agent, builtin, access } as never);
    expect(names("owner")).toEqual(["mine", "projects", "all"]);
    expect(names("manager")).toEqual(["mine", "projects", "all"]);
    expect(names("editor")).toEqual(["mine", "projects"]);
    expect(names("viewer")).toEqual(["mine", "projects"]);
    expect(names("owner", "omni")).toEqual([]);
  });

  it("shows an Editor every filter but All", async () => {
    renderPanel(board, "conv_1", undefined, { access: "editor" });
    expect(await screen.findByTestId("agent-task-filter-projects")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-task-filter-all")).not.toBeInTheDocument();
  });

  it("shows all of Omni's tasks, with no filter control or who asked", async () => {
    const handed = task({ id: "t-handed", via: "Deploys", requested_by: "sam@example.com" });
    renderPanel((filter) => (filter === "all" ? [...board, handed] : board), "conv_1", undefined, {
      access: "owner",
      builtin: "omni",
    });
    expect(await screen.findByTestId("agent-task-t-handed")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-task-filters")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-task-requester-t-handed")).not.toBeInTheDocument();
  });

  it("keeps the picked filter after opening a task and coming back", async () => {
    renderPanel(board, "conv_1", undefined, { access: "manager" });
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("agent-task-filter-all"));
    await user.click(await screen.findByTestId("agent-task-t-work"));
    await user.click(await screen.findByRole("button", { name: "Tasks" }));
    expect(await screen.findByTestId("agent-task-filter-all")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("shows the month's results beside its spend for the owner and Managers", async () => {
    const activity = {
      merged_prs: 7,
      merged_prs_more: false,
      tasks_done: 12,
      tasks_done_more: false,
      since: now - 3600,
      summary: "7 PRs merged · 12 tasks done",
    };
    renderPanel(board, "conv_1", spendBody(), { access: "manager", activity });
    const section = await screen.findByTestId("agent-activity");
    expect(within(section).getByText("Activity")).toBeInTheDocument();
    expect(within(section).getByTestId("agent-activity-summary")).toHaveTextContent(
      "7 PRs merged · 12 tasks done",
    );
    expect(await within(section).findByTestId("agent-spend")).toHaveTextContent(
      "$312 of $500 this month",
    );
  });

  it("shows an Editor no Activity", async () => {
    renderPanel(board, "conv_1", undefined, {
      access: "editor",
      activity: { summary: "7 PRs merged · 12 tasks done" },
    });
    expect(await screen.findByTestId("agent-tasks-waiting")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-activity")).not.toBeInTheDocument();
  });
});
