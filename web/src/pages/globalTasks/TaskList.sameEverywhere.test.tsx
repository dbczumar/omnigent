import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { GlobalTask, RecoveryAsk } from "@/lib/globalTasksApi";
import { authenticatedFetch } from "@/lib/identity";
import { GlobalTasksPage } from "@/pages/GlobalTasksPage";
import { ProjectTaskList } from "@/projectHome/ProjectTaskList";
import { AgentTasksPanel } from "@/shell/agentTasks/AgentTasksPanel";

vi.mock("@/lib/identity", () => ({
  authenticatedFetch: vi.fn(),
  getCurrentUserId: () => "me@example.com",
  resolveIdentity: async () => undefined,
  subscribeIdentity: () => () => undefined,
}));
vi.mock("@/hooks/useViewerId", () => ({ useViewerId: () => "me@example.com" }));

const fetchMock = vi.mocked(authenticatedFetch);
const now = Math.floor(Date.now() / 1000);

function task(overrides: Partial<GlobalTask>): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-agent",
    project_name: "Builder",
    title: "Task",
    latest_update: "",
    stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: "me@example.com",
    owner_id: null,
    agent: "Builder",
    agent_id: "p-agent",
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

// One of each kind of row: a question, an older server's stuck task with a sub-task count and a hand-off,
// an overdue Urgent task realized through a project, a task nobody has picked up, and one
// of another agent's.
const tasks: GlobalTask[] = [
  task({
    id: "t-ask",
    title: "Pick the export format",
    needs_you: true,
    needs_human: "@me@example.com CSV or JSON?",
    ask: {
      reason: "question",
      question: "@me@example.com CSV or JSON?",
      responders: ["me@example.com"],
      options: ["CSV", "JSON"],
    },
  }),
  task({
    id: "t-stuck",
    number: 2,
    title: "Fix the flaky export test",
    latest_update: "@me@example.com approved the plan.",
    stuck: true,
    stuck_reason: "its thread has no machine to run on",
    progress: { done: 1, total: 3, state: "in_progress" },
    hand_off: { agent: "Tester", session_id: "s-1", since: 0, started: true, stalled: false },
    via: "Tester",
  }),
  task({
    id: "t-late",
    number: 3,
    title: "Move the team to the new build",
    priority: "urgent",
    target_date: "2020-01-02",
    task_project: { id: "p-build", name: "New build" },
  }),
  task({ id: "t-new", number: 4, title: "Draft the notes", started: false }),
  // Another agent's task on this board: no list leaves its agent out.
  task({
    id: "t-other",
    number: 5,
    title: "Review the docs",
    latest_update: "Read the first draft.",
    agent: "Reviewer",
    agent_id: "p-reviewer",
  }),
];

// Two tasks one cause stalled: each is a Needs you row with the cause's question.
const stalled: GlobalTask[] = [
  task({ id: "t-r1", number: 6, title: "Index the archive" }),
  task({ id: "t-r2", number: 7, title: "Rebuild the search page" }),
];
const recoveryAsks: RecoveryAsk[] = [
  {
    id: "r-1",
    question: "It hasn't picked up new work in 5h. Restart it?",
    options: [
      { id: "restart_agent", label: "Restart" },
      { id: "leave", label: "Leave it" },
    ],
    ticket_ids: ["t-r1", "t-r2"],
    raised_at: 1,
    cause: { kind: "receiver_down", agent: "Builder", agent_id: "p-agent" },
  },
];

function serve(data: GlobalTask[] = [...tasks, ...stalled]) {
  fetchMock.mockImplementation(async (path) => {
    const url = String(path);
    if (url.startsWith("/v1/factory/tasks?"))
      return new Response(
        JSON.stringify({
          data,
          projects: [],
          truncated: false,
          recovery_asks: recoveryAsks,
        }),
      );
    if (url === "/v1/omni-agents")
      return new Response(
        JSON.stringify({ data: [{ id: "p-agent", project_id: "p-agent", name: "Builder" }] }),
      );
    // The agent's spend is for its owner and Managers; this viewer is neither.
    return new Response(JSON.stringify({ detail: "Not found" }), { status: 404 });
  });
}

function mount(node: React.ReactNode) {
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

/** A listed row's markup, as the list's own agent leaves it: no agent name in its cell or hover. */
function rowWithoutAgent(id: string): string {
  const row = screen.getByTestId(`global-task-${id}`).cloneNode(true) as HTMLElement;
  const agent = row.querySelector(`[data-testid="task-row-agent-${id}"]`);
  agent?.replaceChildren();
  agent?.removeAttribute("title");
  return row.outerHTML.replaceAll("Builder · ", "");
}

/** Each listed row's markup, keyed by task, with the list's grouping as headings. */
async function listed(): Promise<{
  groups: string[];
  rows: Record<string, string>;
  rowsWithoutAgent: Record<string, string>;
  recovery: string;
}> {
  const list = await screen.findByTestId("global-tasks-list");
  await screen.findByTestId("global-task-t-ask");
  const groups = [...list.children].map((group) => group.getAttribute("data-testid") ?? "");
  const rows = Object.fromEntries(
    tasks.map((item) => [item.id, screen.getByTestId(`global-task-${item.id}`).outerHTML]),
  );
  const rowsWithoutAgent = Object.fromEntries(
    tasks.map((item) => [item.id, rowWithoutAgent(item.id)]),
  );
  const recovery = stalled.map((item) => rowWithoutAgent(item.id)).join("");
  return { groups, rows, rowsWithoutAgent, recovery };
}

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
});

describe("one task list everywhere", () => {
  it("renders the same tasks identically on the Tasks page, an agent's Tasks tab and a project page", async () => {
    serve();
    mount(<GlobalTasksPage />);
    const page = await listed();
    cleanup();

    serve();
    mount(<ProjectTaskList projectId="p-build" />);
    const project = await listed();
    expect(project.groups).toEqual(page.groups);
    for (const item of tasks) expect(project.rows[item.id]).toBe(page.rows[item.id]);
    cleanup();

    serve();
    mount(<AgentTasksPanel projectId="p-agent" conversationId="conv_1" />);
    const panel = await listed();

    // An unpicked task waits under To do, after the work in progress.
    expect(page.groups).toEqual([
      "global-tasks-needs-you",
      "global-tasks-group-in-progress",
      "global-tasks-group-to-do",
    ]);
    expect(panel.groups).toEqual(page.groups);
    // Each stalled task is a Needs you row in every list, with the question and its answers.
    expect(project.recovery).toBe(page.recovery);
    expect(panel.recovery).toBe(page.recovery);
    const needsYou = screen.getByTestId("global-tasks-needs-you");
    for (const item of stalled) {
      const row = within(needsYou).getByTestId(`global-task-${item.id}`);
      expect(within(row).getByTestId(`task-row-question-${item.id}`)).toHaveTextContent(
        /^It hasn't picked up new work in 5h\. Restart it\?$/,
      );
      // The answers wait behind the row's Reply.
      expect(within(row).queryByRole("button", { name: "Restart" })).toBeNull();
      fireEvent.click(within(row).getByTestId(`task-row-reply-${item.id}`));
      expect(within(row).getByRole("button", { name: "Restart" })).toBeInTheDocument();
      expect(within(row).getByRole("button", { name: "Leave it" })).toBeInTheDocument();
    }
    // The agent's own tab doesn't name the agent on each row; otherwise the row is the same.
    for (const item of tasks)
      expect(panel.rowsWithoutAgent[item.id]).toBe(page.rowsWithoutAgent[item.id]);
    expect(page.rows["t-late"]).toContain('title="Builder"');
    expect(panel.rows["t-other"]).toBe(page.rows["t-other"]);
    expect(screen.getByTestId("global-task-t-other")).toHaveAttribute(
      "title",
      "Read the first draft.",
    );
    expect(screen.getByTestId("task-row-agent-t-other")).toHaveAttribute("title", "Reviewer");
    // The shared row carries every flag in both places, and none of them is Stuck.
    expect(screen.getByTestId("global-tasks-list")).not.toHaveTextContent(/stuck/i);
    // The hand-off leads the hover, which holds the row's text that isn't on the line.
    expect(screen.getByTestId("global-task-t-stuck").getAttribute("title")).toMatch(
      /^Handed to Tester, working on it · /,
    );
    expect(screen.getByTestId("task-row-overdue-t-late")).toHaveTextContent("Overdue");
    // The row's line holds no progress count, and the via is in its hover.
    expect(screen.getByTestId("global-task-t-stuck").getAttribute("title")).toContain("via Tester");
    expect(screen.getByTestId("global-task-t-stuck")).not.toHaveTextContent("1/3 done");
    expect(screen.getByTestId("task-row-question-t-ask")).toHaveTextContent("CSV or JSON?");
    expect(screen.getByTestId("task-row-question-t-ask")).not.toHaveTextContent("@me");
  });

  it("reads every list through the same endpoint, scoped by board for an agent or project", async () => {
    serve();
    mount(<GlobalTasksPage />);
    await listed();
    cleanup();
    serve();
    mount(<AgentTasksPanel projectId="p-agent" conversationId="conv_1" />);
    await listed();
    cleanup();
    serve();
    mount(<ProjectTaskList projectId="p-build" />);
    await listed();
    const reads = fetchMock.mock.calls
      .map(([path]) => String(path))
      .filter((path) => path.startsWith("/v1/factory/tasks"));
    expect(reads).toEqual([
      "/v1/factory/tasks?show=mine&done_days=365",
      "/v1/factory/tasks?done_days=365&project=p-agent&filter=mine",
      "/v1/factory/tasks?show=all&done_days=365&project=p-build",
    ]);
  });

  it("names the agent a task was handed to in both lists, and its own agent when it wasn't", async () => {
    const handed = task({
      id: "t-handed",
      number: 8,
      title: "Draft the release notes",
      agent: "Builder",
      agent_id: "p-agent",
      hand_off: {
        agent: "Tester",
        agent_id: "p-tester",
        agent_icon: "pogo",
        session_id: "s-2",
        since: 0,
        started: true,
        stalled: false,
      },
    });
    const own = task({ id: "t-own", number: 9, title: "Answer the release question" });
    serve([handed, own]);
    mount(<GlobalTasksPage />);
    const pageCell = await screen.findByTestId("task-row-agent-t-handed");
    expect(pageCell).toHaveAttribute("title", "Tester");
    expect(screen.getByTestId("task-row-agent-t-own")).toHaveAttribute("title", "Builder");
    const pageAvatar = pageCell.innerHTML;
    cleanup();

    serve([handed, own]);
    mount(<AgentTasksPanel projectId="p-agent" conversationId="conv_1" />);
    const panelCell = await screen.findByTestId("task-row-agent-t-handed");
    expect(panelCell).toHaveAttribute("title", "Tester");
    expect(panelCell.innerHTML).toBe(pageAvatar);
    expect(screen.getByTestId("task-row-agent-t-own")).toHaveAttribute("title", "Builder");
  });

  it("leaves the agent cell empty only where no agent has the task", async () => {
    // A hand-off with no receiving agent names none, rather than the agent that filed it.
    const nameless = task({
      id: "t-nameless",
      number: 8,
      title: "Hand it on",
      agent: "Builder",
      agent_id: "p-agent",
      hand_off: { agent: "", session_id: null, since: 0, started: null, stalled: false },
    });
    const unassigned = task({
      id: "t-unassigned",
      number: 9,
      title: "Nobody has it",
      agent: null,
      agent_id: null,
      project_id: "p-build",
      project_name: "New build",
    });
    serve([nameless, unassigned]);
    mount(<GlobalTasksPage />);
    expect(await screen.findByTestId("task-row-agent-t-nameless")).not.toHaveAttribute("title");
    expect(screen.getByTestId("task-row-agent-t-nameless")).toBeEmptyDOMElement();
    expect(screen.getByTestId("task-row-agent-t-unassigned")).toBeEmptyDOMElement();
    cleanup();

    serve([nameless, unassigned]);
    mount(<AgentTasksPanel projectId="p-agent" conversationId="conv_1" />);
    expect(await screen.findByTestId("task-row-agent-t-nameless")).not.toHaveAttribute("title");
    expect(screen.getByTestId("task-row-agent-t-nameless")).toBeEmptyDOMElement();
    expect(screen.getByTestId("task-row-agent-t-unassigned")).toBeEmptyDOMElement();
  });

  it("shows the viewer's question without its @address on the Tasks page and in the agent's tab", async () => {
    async function asked(node: React.ReactNode) {
      serve();
      mount(node);
      const row = await screen.findByTestId("global-task-t-ask");
      expect(within(row).getByTestId("task-row-question-t-ask")).toHaveTextContent("CSV or JSON?");
      expect(row).not.toHaveTextContent("@me@example.com");
      cleanup();
    }
    await asked(<GlobalTasksPage />);
    await asked(<AgentTasksPanel projectId="p-agent" conversationId="conv_1" />);
  });
});
