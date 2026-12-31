import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { type GlobalTask, seedNewAgentTasks } from "@/lib/globalTasksApi";
import { authenticatedFetch } from "@/lib/identity";
import { OMNI_AGENT_TASK_CHAT_LABEL } from "@/lib/omniAgentsApi";
import {
  focusNextAgentThread,
  getFocusedTask,
  openTask,
  peekNextAgentThreadFocus,
  resetTaskFocusForTesting,
  showTaskDetail,
  useTaskDetailHostedByPanel,
} from "@/store/taskFocus";
import { AgentTasksPanel, useAgentTasksWaitingCount } from "./AgentTasksPanel";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));
vi.mock("@/hooks/useViewerId", () => ({ useViewerId: () => "me@example.com" }));
// The detail reads a ticket's full record from other endpoints and has its own tests; here it
// only needs to say which task the panel opened and offer the way back.
vi.mock("./TaskDetail", () => ({
  TaskDetail: ({
    ticketId,
    onBack,
    backLabel,
    onOpenTask,
  }: {
    projectId: string;
    ticketId: string;
    onBack: () => void;
    backLabel?: string;
    onOpenTask?: (task: { projectId: string; ticketId: string; title: string }) => void;
  }) => (
    <div data-testid="task-detail">
      Detail of {ticketId}
      <button type="button" onClick={onBack}>
        {backLabel ?? "Tasks"}
      </button>
      <button
        type="button"
        onClick={() =>
          onOpenTask?.({ projectId: "other-board", ticketId: "t-related", title: "Related task" })
        }
      >
        Open related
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
    // Moved most recently, so it leads Waiting on you.
    updated_at: now - 5,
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
    tasks: {
      status: "ready",
      days: 29,
      by_task: { "t-own": 4_500_000 },
      coordination_micros: 307_500_000,
    },
    ...overrides,
  };
}

function renderPanel(
  rows: GlobalTask[] | ((filter: string | null) => GlobalTask[]) = board,
  conversationId: string | null = "conv_1",
  spend?: object,
  agent: Record<string, unknown> = {},
  shown = true,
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
    const thread = /^\/v1\/omni-agents\/([^/]+)\/(?:thread|tasks\/[^/]+\/chat)$/.exec(url);
    if (thread) {
      const chat = threads[thread[1]!];
      // An agent the viewer can't chat with reads as missing.
      if (chat === undefined || chat === "forbidden")
        return new Response(JSON.stringify({ detail: "Not found" }), { status: 404 });
      return new Response(JSON.stringify({ agent_id: thread[1], conversation_id: chat }), {
        status: 200,
      });
    }
    if (url === "/v1/projects/p-agent/waiting-sessions") {
      const data = agentSessions.map((entry) => entry.row);
      return new Response(JSON.stringify({ data }), { status: 200 });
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
        <AgentTasksPanel projectId="p-agent" conversationId={conversationId} shown={shown} />
        <DetailHost conversationId={conversationId} />
        <Location />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function DetailHost({ conversationId }: { conversationId: string | null }) {
  const hosted = useTaskDetailHostedByPanel(conversationId);
  return <output aria-label="Detail host">{hosted ? "panel" : "dialog"}</output>;
}

function Location() {
  const location = useLocation();
  return (
    <>
      <output aria-label="Location">{location.pathname}</output>
      <output aria-label="Search">{location.search}</output>
    </>
  );
}

// The agent's own sessions, each with the prompts its snapshot lists as waiting.
let agentSessions: { row: Record<string, unknown>; pending: unknown[] }[] = [];
// The viewer's chat with each agent, read for its thread and for its chat about any task:
// the chat's id, null before there is one, or "forbidden" when the viewer can't chat with
// the agent.
let threads: Record<string, string | null | "forbidden"> = { "p-agent": "conv_1" };

afterEach(() => {
  agentSessions = [];
  threads = { "p-agent": "conv_1" };
  fetchMock.mockReset();
  resetTaskFocusForTesting();
});

describe("AgentTasksPanel", () => {
  it("lists a session parked on a terminal-only prompt and opens its terminal", async () => {
    agentSessions = [
      {
        row: {
          id: "conv_parked",
          title: "Release notes",
          created_at: now - 60,
          updated_at: now - 5,
          project_id: "p-agent",
          status: "running",
          blocked_on: "approve Write: test_release_notes.py",
          pending_elicitations_count: 0,
          permission_level: 3,
        },
        pending: [],
      },
    ];
    renderPanel([]);
    const waiting = await screen.findByTestId("global-tasks-needs-you");
    expect(
      within(waiting).getByText(
        "Waiting for you in the agent's terminal (approve Write: test_release_notes.py).",
      ),
    ).toBeInTheDocument();
    expect(within(waiting).getByText("1")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-tasks-empty")).toBeNull();

    await userEvent.click(within(waiting).getByRole("button", { name: "Open Terminal view" }));
    expect(screen.getByLabelText("Location")).toHaveTextContent("/c/conv_parked");
    expect(screen.getByLabelText("Search")).toHaveTextContent("?view=terminal");
  });

  it("leaves out a terminal block that already shows as a card, or a finished turn", async () => {
    agentSessions = [
      {
        row: {
          id: "conv_carded",
          title: "Has a card",
          created_at: now - 60,
          updated_at: now - 5,
          project_id: "p-agent",
          status: "running",
          blocked_on: "permission prompt",
          pending_elicitations_count: 1,
          pending_elicitations_revision: 1,
          permission_level: 3,
        },
        pending: [
          {
            elicitation_id: "eli_write",
            params: { message: "Write notes.py?", mode: "form", requested_schema: {} },
          },
        ],
      },
      {
        row: {
          id: "conv_idle",
          title: "Finished",
          created_at: now - 60,
          updated_at: now - 5,
          project_id: "p-agent",
          status: "idle",
          blocked_on: "approve Write: old.py",
          pending_elicitations_count: 0,
          permission_level: 3,
        },
        pending: [],
      },
    ];
    renderPanel([]);
    const waiting = await screen.findByTestId("global-tasks-needs-you");
    expect(await within(waiting).findByText("Write notes.py?")).toBeInTheDocument();
    expect(within(waiting).getByText("1")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-terminal-wait-conv_carded")).toBeNull();
    expect(screen.queryByTestId("agent-terminal-wait-conv_idle")).toBeNull();
  });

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
    const waiting = await screen.findByTestId("global-tasks-needs-you");
    expect(within(waiting).getByText("Write test_release_notes.py?")).toBeInTheDocument();
    expect(within(waiting).getByText("1")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-tasks-empty")).toBeNull();
  });

  it("lists an approval in a teammate's session, read by the agent's project id", async () => {
    agentSessions = [
      {
        // The stream's row shape: a teammate owns it, and cleared fields arrive as null.
        row: {
          id: "conv_teammate",
          title: "Docs pass",
          created_at: now - 600,
          updated_at: now - 500,
          project_id: "p-agent",
          owner: "teammate@example.com",
          parent_session_id: null,
          host_id: null,
          search_snippet: null,
          pending_elicitations_count: 1,
          pending_elicitations_revision: 4,
          permission_level: 2,
        },
        pending: [
          {
            elicitation_id: "eli_docs",
            params: { message: "Edit docs/index.md?", mode: "form", requested_schema: {} },
          },
        ],
      },
    ];
    renderPanel([task({ id: "t-work", title: "Timer wake-ups are never lost" })]);
    const waiting = await screen.findByTestId("global-tasks-needs-you");
    expect(await within(waiting).findByText("Edit docs/index.md?")).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url]) => String(url).startsWith("/v1/sessions?"))).toBe(
      false,
    );
  });

  it("lists a prompt once when the task it holds up already shows it", async () => {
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
            params: { message: "Write test_release_notes.py?", mode: "form", requested_schema: {} },
          },
        ],
      },
    ];
    renderPanel([
      task({
        id: "t-work",
        title: "Timer wake-ups are never lost",
        needs_you: true,
        approval: { session_id: "conv_worker", action: "approve Write" },
      }),
    ]);
    const waiting = await screen.findByTestId("global-tasks-needs-you");
    expect(within(waiting).getByText("Timer wake-ups are never lost")).toBeInTheDocument();
    // The worker's snapshot loads, yet its prompt stays the task's, not a second entry.
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([url]) => String(url) === "/v1/sessions/conv_worker")).toBe(
        true,
      ),
    );
    expect(within(waiting).queryByText("Write test_release_notes.py?")).toBeNull();
    expect(within(waiting).getByText("1")).toBeInTheDocument();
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
    const waiting = await screen.findByTestId("global-tasks-needs-you");
    const ids = (root: HTMLElement) =>
      [...root.querySelectorAll<HTMLElement>('[data-testid^="global-task-"]')].map((row) =>
        row.dataset.testid?.slice("global-task-".length),
      );
    expect(ids(waiting)).toEqual(["w-urgent", "w-high"]);
    expect(ids(screen.getByTestId("global-tasks-group-in-progress"))).toEqual([
      "t-urgent",
      "t-low",
      "t-plain",
    ]);
    expect(
      within(screen.getByTestId("global-task-w-urgent")).getByTestId("urgent-mark"),
    ).toBeInTheDocument();
    expect(
      within(screen.getByTestId("global-task-t-urgent")).getByTestId("urgent-mark"),
    ).toHaveTextContent("Urgent");
    // The Urgent question and the Urgent task, each listed once, as on the Tasks page.
    expect(screen.getAllByTestId("urgent-mark")).toHaveLength(2);
  });

  it("shows each of the agent's tasks' cost", async () => {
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
    // A row's cost is in its hover.
    expect(await screen.findByTestId("global-task-t-own")).toHaveAttribute(
      "title",
      expect.stringContaining("$4.50"),
    );
    // A ticket with no cost of its own, like one working on another task, shows none.
    expect(screen.getByTestId("global-task-t-new").getAttribute("title") ?? "").not.toContain("$");
    // A task handed to another agent is that agent's cost, not this one's.
    expect(screen.getByTestId("global-task-t-handed").getAttribute("title") ?? "").not.toContain(
      "$",
    );
  });

  it("shows no cost on a task nothing has charged yet", async () => {
    renderPanel(
      [task({ id: "t-own", title: "Answer the release question" })],
      "conv_1",
      spendBody({
        limit_micros: null,
        remaining_micros: null,
        tasks: { status: "ready", days: 29, by_task: {} },
      }),
    );
    await screen.findByTestId("global-task-t-own");
    await waitFor(() =>
      expect(fetchMock.mock.calls.map((call) => String(call[0]))).toContain(
        "/v1/omni-agents/p-agent/spend",
      ),
    );
    expect(screen.getByTestId("global-task-t-own").getAttribute("title") ?? "").not.toContain("$");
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
          days: 29,
          by_task: { "t-own": 4_500_000 },
          via: {
            "t-own": [{ agent_id: "p-prs", agent_name: "Authoring PRs", micros: 2_500_000 }],
            "t-handed-off": [{ agent_id: "p-prs", agent_name: "Authoring PRs", micros: null }],
          },
        },
      }),
    );
    expect(await screen.findByTestId("global-task-t-own")).toHaveAttribute(
      "title",
      expect.stringContaining("$4.50 · $2.50 by Authoring PRs"),
    );
    // A task whose work is all on another agent shows only what that agent paid.
    expect(screen.getByTestId("global-task-t-handed-off")).toHaveAttribute(
      "title",
      expect.stringContaining("cost pending by Authoring PRs"),
    );
  });

  it("shows no spend to someone who can't see it", async () => {
    renderPanel([task({ id: "t-own", title: "Answer the release question" })]);
    await screen.findByTestId("global-task-t-own");
    await waitFor(() =>
      expect(fetchMock.mock.calls.map((call) => String(call[0]))).toContain(
        "/v1/omni-agents/p-agent/spend",
      ),
    );
    expect(screen.queryByTestId("agent-spend")).not.toBeInTheDocument();
    expect(screen.getByTestId("global-task-t-own").getAttribute("title") ?? "").not.toContain("$");
  });

  it("keeps a long title to one line on a wide list and wraps it on a phone, as the Tasks page does", async () => {
    renderPanel([task({ id: "t-long", title: "Move the nightly export onto the new scheduler" })]);
    const title = await screen.findByTestId("task-row-title-text-t-long");
    expect(title).toHaveClass("truncate", "@max-[640px]:whitespace-normal");
  });

  it("says a task its agent's monthly limit holds back is paused only in its hover", async () => {
    renderPanel([
      task({ id: "t-paused", title: "Ship the spring release", paused: "budget" }),
      task({ id: "t-done", title: "Cut the branch", state: "done", paused: null }),
    ]);
    const paused = await screen.findByTestId("global-task-t-paused");
    expect(paused).not.toHaveTextContent("Paused");
    expect(paused).toHaveAttribute(
      "title",
      expect.stringMatching(/^Paused: its agent reached its monthly spend limit/),
    );
    expect(within(paused).queryByText("Build")).not.toBeInTheDocument();
  });

  it("names the agent a task went via in its hover, and not on the others", async () => {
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
    const handed = await screen.findByTestId("global-task-t-handed");
    expect(handed.getAttribute("title")).toContain("via Deploys");
    expect(screen.getByTestId("global-task-t-own").getAttribute("title")).not.toContain("via");
    expect(
      within(screen.getByTestId("global-tasks-group-in-progress")).getAllByTestId(/^global-task-/),
    ).toHaveLength(2);
  });

  it("spins a running task's state icon with its step, and not a task with no worker", async () => {
    renderPanel([
      task({
        id: "t-running",
        title: "Triage the release",
        running: true,
        spinning: true,
        step: "Reading the release logs",
      }),
      task({
        id: "t-idle",
        title: "Write the summary",
        running: false,
        spinning: false,
        step: "Stale step",
      }),
    ]);
    const running = await screen.findByTestId("task-row-working-t-running");
    expect(running.getAttribute("aria-label")).toBe("Working now: Reading the release logs");
    expect(screen.queryByTestId("task-row-working-t-idle")).toBeNull();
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
    const row = await screen.findByTestId("global-task-t-big");
    const link = within(row).getByRole("button", { name: "Project · Open: New build" });
    expect(link).toHaveTextContent("Project · Open →");
    expect(screen.getByTestId("global-task-t-own")).not.toHaveTextContent("Project");
    await userEvent.click(link);
    expect(screen.getByLabelText("Location")).toHaveTextContent("/projects/New%20build");
    // The project link doesn't also open the task in the panel.
    expect(screen.queryByTestId("task-detail")).toBeNull();
    expect(getFocusedTask("conv_1")).toBeNull();
  });

  it("reads only the agent's board and lists Waiting on you above its tasks", async () => {
    renderPanel();
    const waiting = await screen.findByTestId("global-tasks-needs-you");
    const tasksCalls = fetchMock.mock.calls.filter(([path]) =>
      String(path).startsWith("/v1/factory/tasks"),
    );
    expect(tasksCalls.map(([path]) => path)).toEqual([
      "/v1/factory/tasks?done_days=365&project=p-agent&filter=mine",
    ]);
    const cards = within(waiting).getAllByTestId(/^global-task-/);
    expect(cards[0]).toHaveTextContent("OK to merge PR #123?");
    expect(within(waiting).getByText("Needs you")).toBeInTheDocument();
    expect(screen.getByTestId("global-tasks-list").firstElementChild).toBe(waiting);
    const tasks = screen.getByTestId("global-tasks-group-in-progress");
    expect(within(tasks).getByTestId("global-task-t-work").getAttribute("title")).toMatch(
      /^Both PRs in review\./,
    );
    // An older server's stuck task is in progress here too: there's no Stuck group.
    expect(
      within(tasks)
        .getAllByTestId(/^global-task-/)
        .map((row) => row.dataset.testid),
    ).toEqual(["global-task-t-work", "global-task-t-stuck"]);
    expect(screen.queryByTestId("global-tasks-group-stuck")).toBeNull();
    expect(screen.queryByTestId("task-row-stuck-t-stuck")).toBeNull();
  });

  it("says why an older server flagged a task in its hover, with no Stuck pill", async () => {
    renderPanel([
      task({
        id: "t-handed",
        number: 7,
        title: "Fix the flaky export test",
        stuck: true,
        stuck_reason: "its thread has no machine to run on",
      }),
    ]);
    expect(await screen.findByTestId("global-task-t-handed")).toHaveAttribute(
      "title",
      expect.stringMatching(/^its thread has no machine to run on/),
    );
    expect(screen.queryByTestId("task-row-stuck-t-handed")).toBeNull();
    expect(screen.getByTestId("global-task-t-handed")).not.toHaveTextContent(/Stuck/);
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
    // The hand-off status leads each row's hover.
    expect((await screen.findByTestId("global-task-t-waiting")).getAttribute("title")).toMatch(
      /^Handed to Builder, not started yet/,
    );
    expect(screen.getByTestId("global-task-t-started").getAttribute("title")).toMatch(
      /^Handed to Builder, working on it/,
    );
    expect(screen.queryByTestId("task-row-stuck-t-stalled")).toBeNull();
    const stalled = screen.getByTestId("global-task-t-stalled");
    expect(stalled.getAttribute("title")).toMatch(/^Handed to Builder, not started yet/);
    expect(stalled.getAttribute("title")).not.toContain("hasn't started it after 6 min");
  });

  it("names the task an agent filed a hand-off as, from its acknowledgement", async () => {
    renderPanel([
      task({
        id: "t-acked",
        number: 8,
        title: "Ship the row fixes",
        hand_off: {
          agent: "Builder",
          session_id: "s-1",
          since: 0,
          stalled: false,
          started: true,
          acknowledged: true,
          their_task: "Build step",
        },
      }),
    ]);
    expect((await screen.findByTestId("global-task-t-acked")).getAttribute("title")).toMatch(
      /^Handed to Builder, working on it/,
    );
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
    // Its group names an open task's state, as on the Tasks page; In progress needs no pill.
    const progress = await screen.findByTestId("global-tasks-group-in-progress");
    const work = within(progress).getByTestId("global-task-t-work");
    expect(within(work).queryByTestId("task-row-state-t-work")).toBeNull();
    expect(work).not.toHaveTextContent("In progress");
    expect(work).not.toHaveTextContent("Build");
    expect(
      within(screen.getByTestId("global-tasks-needs-you")).getByTestId("global-task-t-merge"),
    ).toBeInTheDocument();
    // An older server's flagged task has no state of its own: it's in progress, unpilled.
    const stuck = within(progress).getByTestId("global-task-t-stuck");
    expect(stuck).not.toHaveTextContent(/Stuck/);
    expect(screen.queryByTestId("global-tasks-group-stuck")).toBeNull();
    // An older server doesn't say whether a task has started, so it reads as in progress.
    const open = within(progress).getByTestId("global-task-t-open");
    expect(open).not.toHaveTextContent("To do");
    // A task nobody has picked up waits under To do, with the board's To do icon.
    const waiting = within(screen.getByTestId("global-tasks-group-to-do")).getByTestId(
      "global-task-t-waiting",
    );
    expect(within(waiting).getByRole("img", { name: "To do" })).toBeInTheDocument();
    expect(within(work).getByRole("img", { name: "In progress" })).toBeInTheDocument();
    // Done folds away, as on the Tasks page.
    const done = screen.getByTestId("global-tasks-done");
    await userEvent.click(within(done).getByTestId("task-group-toggle-done"));
    const shipped = within(done).getByTestId("global-task-t-done");
    expect(within(shipped).getByRole("img", { name: "Done" })).toBeInTheDocument();
    expect(shipped).not.toHaveTextContent("Released");
  });

  it("shows a task's category on its row and filters the list by Category", async () => {
    renderPanel([
      task({ id: "t-pager", number: 8, title: "Pager fired", category: "Incidents" }),
      task({ id: "t-cut", number: 9, title: "Cut the release", category: "Releases" }),
      task({ id: "t-plain", number: 10, title: "No kind yet" }),
    ]);
    expect(await screen.findByTestId("task-row-category-t-pager")).toHaveTextContent("Incidents");
    // A task with no category shows nothing in its place.
    expect(screen.getByTestId("task-row-category-t-plain")).toBeEmptyDOMElement();
    await userEvent.click(screen.getByTestId("agent-tasks-filter"));
    await userEvent.click(await screen.findByTestId("agent-tasks-filter-category"));
    await userEvent.click(await screen.findByRole("menuitemcheckbox", { name: /Incidents/ }));
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("global-task-t-cut")).toBeNull());
    expect(screen.getByTestId("global-task-t-pager")).toBeInTheDocument();
    expect(screen.queryByTestId("global-task-t-plain")).toBeNull();
    // Its chip clears the filter.
    await userEvent.click(
      within(screen.getByTestId("agent-tasks-chip-category")).getByRole("button"),
    );
    expect(await screen.findByTestId("global-task-t-cut")).toBeInTheDocument();
  });

  it("lists each source in the Filter menu with its icon and count, and filters by it", async () => {
    const from = (kind: string, name: string) => ({
      kind,
      name,
      where: null,
      who: null,
      when: null,
      url: null,
      quote: null,
      automation: null,
    });
    renderPanel([
      task({ id: "t-s1", number: 21, title: "Answer the thread", source: from("slack", "Slack") }),
      task({ id: "t-s2", number: 22, title: "Answer the other", source: from("slack", "Slack") }),
      task({ id: "t-gh", number: 23, title: "Review the issue", source: from("github", "GitHub") }),
      task({ id: "t-old", number: 24, title: "Filed long ago", source: null }),
    ]);
    await userEvent.click(await screen.findByTestId("agent-tasks-filter"));
    await userEvent.click(await screen.findByTestId("agent-tasks-filter-source"));
    expect(await screen.findByTestId("agent-tasks-filter-count-source-slack")).toHaveTextContent(
      "2",
    );
    expect(screen.getByTestId("agent-tasks-filter-count-source-github")).toHaveTextContent("1");
    // Only kinds present are listed: no task came from chat, and an unrecorded one is under none.
    const choices = screen.getAllByRole("menuitemcheckbox");
    expect(choices.map((choice) => choice.textContent)).toEqual(["Slack2", "GitHub1"]);
    expect(choices[0].querySelector("[data-source-kind='slack'] svg")).not.toBeNull();
    await userEvent.click(screen.getByRole("menuitemcheckbox", { name: /Slack/ }));
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("global-task-t-gh")).toBeNull());
    expect(screen.getByTestId("global-task-t-s1")).toBeInTheDocument();
    expect(screen.getByTestId("global-task-t-s2")).toBeInTheDocument();
    expect(screen.queryByTestId("global-task-t-old")).toBeNull();
    expect(screen.getByTestId("agent-tasks-chip-source")).toHaveTextContent(/Source is\s*Slack/);
  });

  it("counts a category's Done tasks in the menu only while Done is open", async () => {
    renderPanel([
      task({ id: "t-fix", number: 11, title: "Fix the flaky test", category: "Bug fix" }),
      task({
        id: "t-fixed",
        number: 12,
        title: "Fixed the timeout",
        category: "Bug fix",
        state: "done",
        stage: { id: "done", name: "Done", is_complete: true, outcome: "done" },
      }),
    ]);
    const countOf = async () => {
      await userEvent.click(await screen.findByTestId("agent-tasks-filter"));
      await userEvent.click(await screen.findByTestId("agent-tasks-filter-category"));
      const count = await screen.findByTestId("agent-tasks-filter-count-category-bug fix");
      const text = count.textContent;
      await userEvent.keyboard("{Escape}{Escape}");
      return text;
    };
    expect(await countOf()).toBe("1");
    await userEvent.click(
      within(screen.getByTestId("global-tasks-done")).getByRole("button", { name: /Done/ }),
    );
    expect(await countOf()).toBe("2");
  });

  it("asks the person to give Omni its first task when its board is empty", async () => {
    renderPanel([], "conv_1", undefined, { builtin: "omni" });
    const empty = await screen.findByTestId("agent-tasks-empty");
    await waitFor(() => expect(empty).toHaveTextContent("Nothing yet."));
    expect(empty).not.toHaveTextContent("No tasks yet");
    expect(empty).toHaveTextContent("Ask Omni for something and it shows up here.");
    expect(screen.queryByTestId("global-tasks-list")).toBeNull();
  });

  it("shows No tasks yet at once on a brand-new agent's board, with no loading state", () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    seedNewAgentTasks(client, "p-agent");
    // The task list never answers, so only the seeded board can show.
    fetchMock.mockImplementation(() => new Promise<Response>(() => {}));
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <AgentTasksPanel projectId="p-agent" conversationId="conv_1" />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(screen.queryByText("Loading tasks…")).toBeNull();
    expect(screen.getByTestId("agent-tasks-empty")).toHaveTextContent("No tasks yet");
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
    const card = await screen.findByTestId("global-task-t-color");
    expect(within(card).getByTestId("task-row-question-t-color")).toHaveTextContent(
      "Which color should you pick?",
    );
    expect(card).not.toHaveTextContent("@me@example.com");
    // A status line's leading mention is who did something, not who's asked.
    const row = screen.getByTestId("global-task-t-row");
    expect(row.getAttribute("title")).toMatch(/^You approved it\./);
    expect(row.getAttribute("title")).not.toContain("@me@example.com");
  });

  it("answers a question in place by commenting on its ticket", async () => {
    renderPanel();
    const card = await screen.findByTestId("global-task-t-merge");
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
    const card = await screen.findByTestId("global-task-t-gated");
    expect(within(card).getByTestId("task-row-question-t-gated")).toHaveTextContent(
      "Waiting on you · approve git checkout",
    );
    await userEvent.click(within(card).getByRole("button", { name: "Reply" }));
    await userEvent.click(within(card).getByRole("button", { name: "Review" }));
    expect(screen.getByLabelText("Location")).toHaveTextContent("/c/c-worker");
  });

  it("answers a question with choices by picking one, never offering Approve", async () => {
    renderPanel();
    const card = await screen.findByTestId("global-task-t-later");
    await userEvent.click(within(card).getByRole("button", { name: "Reply" }));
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

  it("opens a task in the panel beside the chat when the viewer can't chat with the agent", async () => {
    threads = { "p-agent": "forbidden" };
    renderPanel();
    await userEvent.click(await screen.findByTestId("global-task-t-work"));
    expect(await screen.findByTestId("task-detail")).toHaveTextContent("Detail of t-work");
    expect(screen.queryByTestId("global-tasks-list")).toBeNull();
    expect(screen.getByLabelText("Location")).toHaveTextContent(/^\/$/);
    expect(getFocusedTask("conv_1")).toEqual({
      projectId: "p-agent",
      ticketId: "t-work",
      number: 1,
      title: "Timer wake-ups are never lost",
    });
    // Back to the list; the chat stays focused on the task.
    await userEvent.click(screen.getByRole("button", { name: "Tasks" }));
    expect(await screen.findByTestId("global-tasks-list")).toBeInTheDocument();
    expect(getFocusedTask("conv_1")?.ticketId).toBe("t-work");
  });

  it("opens a task in the viewer's thread with the agent, focused on it", async () => {
    threads = { "p-agent": "conv_task" };
    renderPanel();
    await userEvent.click(await screen.findByTestId("global-task-t-work"));
    await waitFor(() =>
      expect(screen.getByLabelText("Location")).toHaveTextContent("/c/conv_task"),
    );
    expect(getFocusedTask("conv_task")?.ticketId).toBe("t-work");
    expect(getFocusedTask("conv_1")).toBeNull();
  });

  it("starts the viewer's thread with the agent on its first open, focused on the task", async () => {
    threads = { "p-agent": null };
    renderPanel();
    await userEvent.click(await screen.findByTestId("global-task-t-work"));
    await waitFor(() =>
      expect(screen.getByLabelText("Search")).toHaveTextContent("?project=Omni&agent=p-agent"),
    );
  });

  it("opens a task's detail in place from the thread itself", async () => {
    renderPanel();
    await userEvent.click(await screen.findByTestId("global-task-t-work"));
    expect(await screen.findByTestId("task-detail")).toHaveTextContent("Detail of t-work");
    expect(screen.getByLabelText("Location")).toHaveTextContent(/^\/$/);
  });

  it("goes back from a task opened from another task to that task, then to the list", async () => {
    renderPanel();
    await userEvent.click(await screen.findByTestId("global-task-t-work"));
    const workTitle = getFocusedTask("conv_1")!.title;
    await userEvent.click(await screen.findByRole("button", { name: "Open related" }));
    expect(screen.getByTestId("task-detail")).toHaveTextContent("Detail of t-related");
    await userEvent.click(screen.getByRole("button", { name: workTitle }));
    expect(screen.getByTestId("task-detail")).toHaveTextContent("Detail of t-work");
    await userEvent.click(screen.getByRole("button", { name: "Tasks" }));
    expect(await screen.findByTestId("global-task-t-work")).toBeVisible();
    expect(screen.queryByTestId("task-detail")).toBeNull();
  });

  it("opens a waiting question's task the same way", async () => {
    renderPanel();
    const card = await screen.findByTestId("global-task-t-later");
    await userEvent.click(within(card).getAllByText("Pick a date for the review sync")[0]!);
    expect(await screen.findByTestId("task-detail")).toHaveTextContent("Detail of t-later");
    expect(getFocusedTask("conv_1")?.ticketId).toBe("t-later");
  });

  it("without a chat, starts the viewer's thread with the agent on the task's first open", async () => {
    threads = { "p-agent": null };
    renderPanel(board, null);
    await userEvent.click(await screen.findByTestId("global-task-t-work"));
    await waitFor(() =>
      expect(screen.getByLabelText("Search")).toHaveTextContent("?project=Omni&agent=p-agent"),
    );
    // The board stays internal.
    expect(screen.getByLabelText("Location")).toHaveTextContent(/^\/$/);
  });

  it("without a chat, opens the viewer's existing thread with the agent", async () => {
    threads = { "p-agent": "conv_omni" };
    renderPanel(board, null);
    await userEvent.click(await screen.findByTestId("global-task-t-work"));
    await waitFor(() =>
      expect(screen.getByLabelText("Location")).toHaveTextContent("/c/conv_omni"),
    );
    expect(getFocusedTask("conv_omni")?.ticketId).toBe("t-work");
  });

  it("without a chat it can read, opens the task on its board", async () => {
    threads = { "p-agent": "forbidden" };
    renderPanel(board, null);
    await userEvent.click(await screen.findByTestId("global-task-t-work"));
    await waitFor(() =>
      expect(screen.getByLabelText("Location")).toHaveTextContent("/projects/p-agent/T-1"),
    );
  });

  it("keeps a task's sub-task and count off its row, and answers a sub-task's question there", async () => {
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
    const card = await screen.findByTestId("global-task-t-launch");
    expect(within(card).getByTestId("task-row-question-t-launch")).toHaveTextContent(
      /^Ship on Friday\?$/,
    );
    expect(card).not.toHaveTextContent("on “Released”");
    expect(card).not.toHaveTextContent("1/3 done");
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
  it("lists only the viewer's requests under Show Mine, and others' under All with who asked", async () => {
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
    expect(await screen.findByTestId("global-task-t-mine")).toBeInTheDocument();
    expect(screen.queryByTestId("global-task-t-theirs")).not.toBeInTheDocument();
    expect(screen.getByTestId("agent-tasks-show")).toHaveTextContent("ShowMine");
    // The Tasks page's own toolbar, with its 44px phone tap height.
    expect(screen.getByTestId("agent-tasks-show")).toHaveClass("max-md:h-11");
    expect(screen.getByTestId("agent-tasks-display")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-task-filters")).not.toBeInTheDocument();
    expect(screen.getByTestId("global-task-t-mine").getAttribute("title")).not.toContain(
      "requested by",
    );

    await user.click(screen.getByTestId("agent-tasks-show"));
    await user.click(await screen.findByRole("menuitemradio", { name: "Everything I can see" }));
    expect(await screen.findByTestId("global-task-t-theirs")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/factory/tasks?done_days=365&project=p-agent&filter=all",
      expect.anything(),
    );
    // The panel is as narrow as a phone, so the menu keeps its short name there.
    expect(screen.getByTestId("agent-tasks-show")).toHaveTextContent("ShowAll");
    expect(screen.getByTestId("global-task-t-theirs").getAttribute("title")).toContain(
      "requested by Sam Lee",
    );
    expect(screen.getByTestId("global-task-t-mine").getAttribute("title")).toContain(
      "requested by you",
    );
  });

  it("offers an Editor the same Show menu, reading what they can see on the board", async () => {
    const step = task({ id: "t-step", title: "A sub-task", requested_by: "sam@example.com" });
    renderPanel((filter) => (filter === "all" ? [step] : []), "conv_1", undefined, {
      access: "editor",
    });
    const user = userEvent.setup();
    expect(await screen.findByText("No tasks yet")).toBeInTheDocument();
    await user.click(screen.getByTestId("agent-tasks-show"));
    await user.click(await screen.findByRole("menuitemradio", { name: "Everything I can see" }));
    expect(await screen.findByTestId("global-task-t-step")).toBeInTheDocument();
  });

  it("regroups the list from Display and sorts it from Sort, as the Tasks page does", async () => {
    renderPanel(board, "conv_1", undefined, { access: "owner" });
    const user = userEvent.setup();
    const list = await screen.findByTestId("global-tasks-list");
    const headings = () =>
      within(list)
        .getAllByRole("heading")
        .map((heading) => heading.textContent?.replace(/\d+$/, ""));
    const byState = headings();
    expect(screen.getByTestId("global-tasks-sort")).toBeInTheDocument();

    await user.click(screen.getByTestId("agent-tasks-display"));
    expect(screen.queryByRole("menuitemradio", { name: "Past 30 days" })).toBeNull();
    await user.click(await screen.findByRole("menuitemradio", { name: "Agent" }));
    await waitFor(() => expect(headings()).not.toEqual(byState));
  });

  it("gives Omni the Tasks page's row: Mine is its central list, All the Tasks page's", async () => {
    const handed = task({ id: "t-handed", via: "Deploys", requested_by: "sam@example.com" });
    const elsewhere = task({ id: "t-elsewhere", title: "On a shared board" });
    renderPanel(
      (filter) => (filter === "all" ? [...board, handed] : [elsewhere]),
      "conv_1",
      undefined,
      {
        access: "owner",
        builtin: "omni",
      },
    );
    const user = userEvent.setup();
    expect(await screen.findByTestId("global-task-t-handed")).toBeInTheDocument();
    expect(screen.getByTestId("agent-tasks-show")).toHaveTextContent("ShowMine");
    expect(screen.getByTestId("agent-tasks-display")).toBeInTheDocument();
    expect(screen.getByTestId("global-task-t-handed")).not.toHaveTextContent("requested by");

    await user.click(screen.getByTestId("agent-tasks-show"));
    await user.click(await screen.findByRole("menuitemradio", { name: "Everything I can see" }));
    expect(await screen.findByTestId("global-task-t-elsewhere")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(
      "/v1/factory/tasks?show=all&done_days=365",
      expect.anything(),
    );
  });

  it("opens another agent's task from Omni's Everything I can see in that agent's thread", async () => {
    threads = { "p-agent": "conv_1", "p-deploys": "conv_deploys" };
    const theirs = task({
      id: "t-theirs",
      project_id: "p-deploys",
      agent: "Deploys",
      agent_id: "p-deploys",
    });
    renderPanel((filter) => (filter === "all" ? board : [theirs]), "conv_1", undefined, {
      access: "owner",
      builtin: "omni",
    });
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("agent-tasks-show"));
    await user.click(await screen.findByRole("menuitemradio", { name: "Everything I can see" }));
    await user.click(await screen.findByTestId("global-task-t-theirs"));
    await waitFor(() =>
      expect(screen.getByLabelText("Location")).toHaveTextContent("/c/conv_deploys"),
    );
  });

  it("opens a task another agent owns in the viewer's chat with that agent about it", async () => {
    threads = { "p-agent": "conv_1", "p-deploys": "conv_deploys" };
    const handed = task({
      id: "t-handed",
      project_id: "p-deploys",
      via: "Deploys",
      agent: "Deploys",
      agent_id: "p-deploys",
    });
    renderPanel([...board, handed], "conv_1", undefined, { access: "owner", builtin: "omni" });
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("global-task-t-handed"));
    await waitFor(() =>
      expect(screen.getByLabelText("Location")).toHaveTextContent("/c/conv_deploys"),
    );
  });

  it("keeps the picked Show after opening a task and coming back", async () => {
    renderPanel(board, "conv_1", undefined, { access: "manager" });
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("agent-tasks-show"));
    await user.click(await screen.findByRole("menuitemradio", { name: "Everything I can see" }));
    await user.click(await screen.findByTestId("global-task-t-work"));
    await user.click(await screen.findByRole("button", { name: "Tasks" }));
    expect(await screen.findByTestId("agent-tasks-show")).toHaveTextContent("ShowAll");
  });

  it("shows no Activity or month's spend, even to the owner and Managers", async () => {
    renderPanel(
      [task({ id: "t-own", title: "Answer the release question" })],
      "conv_1",
      spendBody(),
      { access: "manager" },
    );
    // Each task's cost still shows in its row's hover.
    expect(await screen.findByTestId("global-task-t-own")).toHaveAttribute(
      "title",
      expect.stringContaining("$4.50"),
    );
    expect(screen.queryByText(/merged|tasks done|No activity/)).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-spend")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-spend-coordination")).not.toBeInTheDocument();
  });

  it("names the agent on its own rows as well as any other agent's", async () => {
    renderPanel([
      task({
        id: "t-own",
        title: "Answer the release question",
        latest_update: "Drafted a reply.",
        agent: "Omni",
        agent_id: "p-agent",
      }),
      task({
        id: "t-other",
        number: 2,
        project_id: "p-deploys",
        project_name: "Deploys",
        title: "Deploy the spring release",
        latest_update: "Waiting on the build.",
        agent: "Deploys",
        agent_id: "p-deploys",
      }),
    ]);
    const own = await screen.findByTestId("global-task-t-own");
    expect(own.getAttribute("title")).toMatch(/^Drafted a reply\./);
    expect(own.getAttribute("title")).not.toContain("Omni");
    // Another agent's row names that agent in its cell, and its hover has the update.
    const other = screen.getByTestId("global-task-t-other");
    expect(other.getAttribute("title")).toMatch(/^Waiting on the build\./);
    expect(screen.getByTestId("task-row-agent-t-other")).toHaveAttribute("title", "Deploys");
    expect(screen.getByTestId("task-row-agent-t-own")).toHaveAttribute("title", "Omni");
  });

  it("shows the agent its own task was handed to in the agent cell", async () => {
    renderPanel([
      task({
        id: "t-handed",
        title: "Draft the release notes",
        agent: "Omni",
        hand_off: {
          agent: "Builder",
          session_id: "s-1",
          since: 0,
          stalled: false,
          started: false,
          agent_icon: "pogo",
        },
      }),
    ]);
    const cell = await screen.findByTestId("task-row-agent-t-handed");
    expect(cell).toHaveAttribute("title", "Builder");
    expect(cell.firstElementChild).not.toBeNull();
  });

  it("hosts the task detail only while it is on screen", async () => {
    renderPanel(board, "conv_1", undefined, {}, false);
    expect(screen.getByLabelText("Detail host")).toHaveTextContent("dialog");
  });

  it("hosts the task detail for its chat while shown", async () => {
    renderPanel();
    expect(screen.getByLabelText("Detail host")).toHaveTextContent("panel");
  });
});

describe("AgentTasksPanel over a chat about one task", () => {
  const TASK_REF = { projectId: "p-agent", ticketId: "t-work", number: 1, title: "Work" };

  function renderTaskChatDetail(ticketId: string, onCloseToChat?: () => void) {
    const client = new QueryClient();
    client.setQueryData(["session", "conv_task"], {
      id: "conv_task",
      projectId: "p-agent",
      labels: { [OMNI_AGENT_TASK_CHAT_LABEL]: ticketId },
    });
    openTask("conv_task", TASK_REF);
    showTaskDetail("conv_task");
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <AgentTasksPanel
            projectId="p-agent"
            conversationId="conv_task"
            onCloseToChat={onCloseToChat}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("goes back to the chat from the task it is about", async () => {
    const closeToChat = vi.fn();
    renderTaskChatDetail("t-work", closeToChat);
    await userEvent.click(screen.getByRole("button", { name: "Chat" }));
    expect(closeToChat).toHaveBeenCalledOnce();
    expect(screen.queryByTestId("task-detail")).toBeNull();
  });

  it("goes back to the task a sub-task was opened from, still in the panel", async () => {
    const closeToChat = vi.fn();
    renderTaskChatDetail("t-work", closeToChat);
    await userEvent.click(screen.getByRole("button", { name: "Open related" }));
    await userEvent.click(screen.getByRole("button", { name: "Work" }));
    expect(closeToChat).not.toHaveBeenCalled();
    expect(screen.getByTestId("task-detail")).toHaveTextContent("Detail of t-work");
  });

  it("goes back to the list from another task, or where nothing closes the panel", async () => {
    const closeToChat = vi.fn();
    renderTaskChatDetail("t-other", closeToChat);
    await userEvent.click(screen.getByRole("button", { name: "Tasks" }));
    expect(closeToChat).not.toHaveBeenCalled();
  });
});

it("counts what's waiting without reading the board's stages, which only a row menu needs", async () => {
  fetchMock.mockImplementation(async (path) => {
    const url = String(path);
    if (url.startsWith("/v1/factory/tasks?")) {
      return new Response(JSON.stringify({ data: board, projects: [], truncated: false }), {
        status: 200,
      });
    }
    return new Response(JSON.stringify({ data: [] }), { status: 200 });
  });
  function Count() {
    return <span data-testid="count">{useAgentTasksWaitingCount("p-agent")}</span>;
  }
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <Count />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await waitFor(() => expect(screen.getByTestId("count").textContent).toBe("2"));
  expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/factory"))).toBe(false);
});

describe("AgentTasksPanel on an agent's new chat", () => {
  const WAITING = { projectId: "p-agent", ticketId: "t-wait", number: 4, title: "Pick a color" };

  it("shows the task the agent's first thread will open on", async () => {
    focusNextAgentThread("p-agent", WAITING);
    renderPanel(board, null);
    expect(await screen.findByTestId("task-detail")).toHaveTextContent("Detail of t-wait");
  });

  it("goes back to the list and drops the task from the first message", async () => {
    focusNextAgentThread("p-agent", WAITING);
    renderPanel(board, null);
    await userEvent.click(await screen.findByRole("button", { name: "Tasks" }));
    expect(screen.queryByTestId("task-detail")).toBeNull();
    expect(peekNextAgentThreadFocus("p-agent")).toBeNull();
  });

  it("opens a related task in the detail's place", async () => {
    focusNextAgentThread("p-agent", WAITING);
    renderPanel(board, null);
    await userEvent.click(await screen.findByRole("button", { name: "Open related" }));
    expect(await screen.findByTestId("task-detail")).toHaveTextContent("Detail of t-related");
    expect(peekNextAgentThreadFocus("p-agent")).toMatchObject({ ticketId: "t-related" });
  });

  it("lists the tasks when no task is waiting to open", async () => {
    renderPanel(board, null);
    expect(await screen.findByTestId("agent-tasks-panel")).toBeTruthy();
    expect(screen.queryByTestId("task-detail")).toBeNull();
  });
});
