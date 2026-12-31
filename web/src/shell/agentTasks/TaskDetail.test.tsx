// The task detail (the ticket panel in an agent chat) and the task tray through real hooks,
// with a fake server behind fetch.
import type { ReactNode } from "react";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import type {
  FactoryStage,
  RelatedTicket,
  Ticket,
  TicketEvent,
  TicketSession,
} from "@/lib/factoryApi";
import { globalTaskKeys, type Subtask, type TaskSubtasks } from "@/lib/globalTasksApi";
import { LEVEL_EDIT, LEVEL_MANAGE, LEVEL_READ } from "@/lib/permissionsApi";
import { OMNI_AGENT_THREAD_LABEL } from "@/lib/omniAgentsApi";
import { useSessionTasksActions } from "@/store/sessionTasksActions";
import {
  getFocusedTask,
  openTask,
  resetTaskFocusForTesting,
  useTaskDetailShown,
} from "@/store/taskFocus";
import { MobilePanelDrawer } from "@/shell/MobilePanelDrawer";
import { TaskComposerTray, useTaskFocusLink } from "./TaskComposerTray";
import {
  SLACK_THREAD_LABEL,
  TARGET_DATE_LABEL,
  VIA_SLACK_LABEL,
} from "@/projectHome/factoryTicketLabels";
import { TICKET_SECTION_HEADING_CLASS } from "@/projectHome/factoryBoardStyles";
import { formatTargetDate, TaskDetail, taskState } from "./TaskDetail";

const VIEWER = "ada@example.com";
const FILED_AT = 1_767_009_600;
/** A day as the viewer's own locale and time zone show it, like the component does. */
const shortDay = (date: Date) =>
  date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
const PROJECT_ID = "proj1";
const TICKET_ID = "tick1";
const PROJECT = `/v1/projects/${PROJECT_ID}`;
/** The project a task was realized through, which its `project` label names by id. */
const TICKET = `${PROJECT}/tickets/${TICKET_ID}`;
let taskProjectReads = 0;
const TASK_PROJECT = {
  id: "c6641b79ce434a56934e449c6b7d788a",
  name: "New build",
  config: { omni_task: { board: "proj1", ticket_id: "tick1" } } as Record<string, unknown>,
};
const BUILDER_ID = "role_builder";
const PULL_REQUESTS = [
  "https://github.com/example/repo/pull/41",
  "https://github.com/example/repo/pull/42",
];

interface FakeServer {
  ticket: Ticket;
  /** The conversation of the viewer's chat about the task, once it exists. */
  taskChat: string | null;
  /** How many times the task's chat was opened, starting it or not. */
  taskChatOpens: number;
  /** A failing status for reads of the task's chat, as for a task out of the viewer's reach. */
  taskChatReadStatus?: number;
  /** The board's own task list never answers, as a big board's can take seconds. */
  boardListHangs?: boolean;
  /** The board's own task list answers without this task. */
  boardListOmits?: boolean;
  /** Every task list answers without this task, so the detail has no row to read its state from. */
  listOmits?: boolean;
  events: TicketEvent[];
  permissionLevel: number;
  comments: string[];
  subtasks: TaskSubtasks;
  subtaskWrites: { method: string; path: string; body: Record<string, unknown> }[];
  stageWrites: Record<string, unknown>[];
  ownerHandoffs?: boolean;
  /** Why the server refuses a stage move, if it does. */
  stageRefusal?: string;
  /** Whether the ticket is on Omni's own board, so Omni stands in for its roles. */
  onAgentBoard: boolean;
  settingsFail: boolean;
  sessions: Partial<TicketSession>[];
  /** Whether the agent's Tasks list says anyone has picked the task up. */
  started?: boolean;
  /** Whether the Tasks list says something under the task waits on the viewer. */
  needsYou?: boolean;
  /** Whether the Tasks list flags the task Stuck. */
  stuck?: boolean;
  /** The Tasks list's word on a hand-off, for a task handed to another agent. */
  handOff?: Record<string, unknown> | null;
  /** Pull requests whose changed files were read, in order. */
  fileReads: string[];
  /** Files attached to the task, which its agent made. */
  madeFiles: Record<string, unknown>[];
  /** How many times the agent's spend was read for the task's cost row. */
  spendReads: number;
  /** Sub-tasks' own tickets, by their path. */
  subtaskTickets?: Record<string, Ticket>;
  /** Comments posted on those sub-tasks, with the path they went to. */
  subtaskComments?: { path: string; text: string }[];
  /** The viewer's level on a sub-task's board, by its project id. */
  subtaskBoardLevels?: Record<string, number>;
  /** Sub-tasks' events, by their ticket's path. */
  subtaskEvents?: Record<string, TicketEvent[]>;
  /** The tickets GET …/related returns. */
  related?: RelatedTicket[];
}

const OMNI = {
  object: "omni_agent",
  id: "agent_omni",
  project_id: PROJECT_ID,
  name: "Omni",
  description: "",
  instructions: "",
  builtin: "omni",
  owner: VIEWER,
  icon: "starfish",
  worker_harness: null,
};

function subtask(id: string, title: string, overrides: Partial<Subtask> = {}): Subtask {
  return {
    project_id: PROJECT_ID,
    ticket_id: id,
    number: null,
    title,
    status: "not_started",
    target_date: null,
    question: null,
    needs_you: false,
    dropped_by: null,
    hidden: false,
    editable: true,
    updated_at: null,
    ...overrides,
  };
}

let server: FakeServer;

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function ticket(): Ticket {
  return {
    id: TICKET_ID,
    number: 17,
    title: "Ship the payments retry",
    description: "**Done when:** retries are idempotent.",
    stage_id: "in_progress",
    labels: [
      { key: "assignee", value: BUILDER_ID, identity_id: BUILDER_ID },
      { key: TARGET_DATE_LABEL, value: "2027-01-09" },
    ],
    latest_update: "PR #42 is waiting on your approval.",
    requested_by: "grace@example.com",
    owner_id: VIEWER,
    comment_count: 1,
    last_position: 1,
    priority: 0,
    updated_at: 1_767_000_000,
    created_at: FILED_AT,
    ask: { reason: "question", question: "Approve #42?", responders: [VIEWER] },
  };
}

function event(position: number, text: string): TicketEvent {
  return {
    id: `event-${position}`,
    position,
    kind: "comment",
    user_id: null,
    session_id: "conv_builder",
    payload: { text },
    created_at: 1_767_000_000 + position,
  };
}

beforeEach(() => {
  resetTaskFocusForTesting();
  server = {
    ticket: ticket(),
    taskChat: null,
    taskChatOpens: 0,
    events: [event(1, "Opened both pull requests.")],
    permissionLevel: LEVEL_MANAGE,
    comments: [],
    subtasks: { task_id: TICKET_ID, progress: null, data: [] },
    subtaskWrites: [],
    stageWrites: [],
    onAgentBoard: true,
    settingsFail: false,
    sessions: [{ session_id: "conv_builder" }],
    fileReads: [],
    madeFiles: [],
    spendReads: 0,
  };
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const path = url.pathname;
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : {};
    if (path === "/v1/me") return json({ user_id: VIEWER });
    if (path === `/v1/projects/${TASK_PROJECT.id}`) {
      taskProjectReads += 1;
      return json(TASK_PROJECT);
    }
    if (path === "/v1/factory/tasks" && server.boardListHangs && url.searchParams.has("project"))
      return new Promise<Response>(() => {});
    if (path === "/v1/factory/tasks" && server.boardListOmits && url.searchParams.has("project"))
      return json({ truncated: false, projects: [], agents: [], data: [] });
    if (path === "/v1/factory/tasks" && server.listOmits)
      return json({ truncated: false, projects: [], agents: [], data: [] });
    if (path === "/v1/factory/tasks")
      return json({
        truncated: false,
        projects: [],
        agents: [],
        data: [
          {
            id: TICKET_ID,
            project_id: PROJECT_ID,
            stage:
              server.ticket.stage_id === "dropped"
                ? { id: "dropped", name: "Won't do", is_complete: true, outcome: "cancelled" }
                : server.ticket.stage_id === "shipped"
                  ? { id: "shipped", name: "Shipped", is_complete: true, outcome: "done" }
                  : server.ticket.stage_id === "review"
                    ? { id: "review", name: "Review", is_complete: false, outcome: null }
                    : { id: "in_progress", name: "Build", is_complete: false, outcome: null },
            needs_you: server.needsYou ?? false,
            started: server.started,
            stuck: server.stuck ?? false,
            hand_off: server.handOff ?? null,
          },
        ],
      });
    if (path === "/v1/info") return json(FALLBACK_SERVER_INFO);
    if (path === "/v1/omni-agents") return json({ data: server.onAgentBoard ? [OMNI] : [] });
    if (path === `${TICKET}/sessions`) return json({ data: server.sessions, next_cursor: null });
    if (path === `${TICKET}/related`)
      return json({ data: server.related ?? [], next_cursor: null });
    if (path === TICKET && method === "GET") return json(server.ticket);
    const subtaskBoard = /^\/v1\/projects\/([^/]+)\/factory$/.exec(path)?.[1];
    const subtaskLevel = subtaskBoard && server.subtaskBoardLevels?.[subtaskBoard];
    if (subtaskLevel)
      return json({
        enabled: true,
        mandate: "",
        permission_level: subtaskLevel,
        stages: { stages: [] },
      });
    const subtaskEvents = server.subtaskEvents?.[path.replace(/\/events$/, "")];
    if (subtaskEvents && path.endsWith("/events"))
      return json({ data: subtaskEvents, next_cursor: null });
    const subtaskTicket = server.subtaskTickets?.[path.replace(/\/comments$/, "")];
    if (subtaskTicket && method === "GET" && !path.endsWith("/comments"))
      return json(subtaskTicket);
    if (subtaskTicket && path.endsWith("/comments") && method === "POST") {
      (server.subtaskComments ??= []).push({ path, text: body.text });
      return json({ ticket: subtaskTicket, comment: event(1, body.text) });
    }
    if (path === `${PROJECT}/factory` && server.settingsFail)
      return new Response("{}", { status: 500 });
    if (path === `${PROJECT}/factory`)
      return json({
        enabled: true,
        mandate: "",
        permission_level: server.permissionLevel,
        ticket_owner_handoffs: server.ownerHandoffs ?? false,
        stages: {
          stages: [
            { id: "in_progress", name: "Build" },
            { id: "review", name: "Review" },
            { id: "dropped", name: "Won't do", is_complete: true, outcome: "cancelled" },
            { id: "shipped", name: "Shipped", is_complete: true, outcome: "done" },
          ],
        },
      });
    if (path === `${PROJECT}/identities`)
      return json({
        data: [
          {
            id: BUILDER_ID,
            name: "Builder",
            is_lead: false,
            instructions: "",
            session_overrides: {},
            active_session_id: "conv_builder",
          },
        ],
        next_cursor: null,
        router_identity_id: null,
      });
    if (path === `${TICKET}/pull-requests`)
      return json({ data: PULL_REQUESTS.map((link) => ({ url: link })), next_cursor: null });
    if (path === `${TICKET}/pull-requests/status`)
      return json({
        data: PULL_REQUESTS.map((link) => ({
          url: link,
          state: "OPEN",
          is_draft: false,
          merge_state_status: null,
          checks_supported: true,
          checks: { failing: 0, pending: 0, total: 1 },
        })),
      });
    if (path === `${TICKET}/pull-requests/files`) {
      const link = url.searchParams.get("url");
      server.fileReads.push(link ?? "");
      return json({
        url: link,
        truncated: false,
        files: link?.endsWith("/41")
          ? [
              { path: "pay/retry.py", status: "modified", additions: 12, deletions: 3 },
              {
                path: "pay/idempotency.py",
                status: "renamed",
                additions: 0,
                deletions: 0,
                previous_path: "pay/keys.py",
              },
            ]
          : [{ path: "tests/test_retry.py", status: "added", additions: 40, deletions: 0 }],
      });
    }
    if (path === `/v1/omni-agents/${PROJECT_ID}/spend`) {
      server.spendReads += 1;
      return json({
        tracked: true,
        spent_micros: 0,
        limit_micros: null,
        tasks: { status: "ready", days: 29, by_task: {}, via: {} },
      });
    }
    if (path === `/v1/omni-agents/${OMNI.id}/tasks/${TICKET_ID}/chat`) {
      if (method === "GET" && server.taskChatReadStatus)
        return json({ detail: "Not found" }, server.taskChatReadStatus);
      const conversationId = server.taskChat;
      if (method === "POST") {
        server.taskChatOpens += 1;
        server.taskChat = "conv_task";
      }
      return json({
        agent_id: OMNI.id,
        ticket_id: TICKET_ID,
        conversation_id: method === "POST" ? "conv_task" : conversationId,
        created: method === "POST" && conversationId === null,
        launch: null,
      });
    }
    if (path === `${TICKET}/attachments`)
      return json({
        data: server.madeFiles.map((file, index) => ({
          event_id: `output-${index}`,
          position: index + 1,
          output: { type: "file", file_id: file.id },
          file,
        })),
        next_cursor: null,
      });
    if (path.startsWith(`${TICKET}/sub-tasks`)) {
      if (method !== "GET") server.subtaskWrites.push({ method, path, body });
      return json(server.subtasks);
    }
    if (path === `${TICKET}/events`)
      return json({ data: server.events.filter((entry) => entry.position > 0), next_cursor: null });
    if (path === `${TICKET}/comments` && method === "POST") {
      server.comments.push(body.text);
      const entry = { ...event(server.events.length + 1, body.text), session_id: null };
      entry.user_id = VIEWER;
      server.events.push(entry);
      server.ticket = { ...server.ticket, last_position: entry.position };
      return json({ ticket: server.ticket, comment: entry });
    }
    if (path === TICKET && method === "PATCH" && body.stage_id) {
      server.stageWrites.push(body);
      if (server.stageRefusal) return json({ detail: server.stageRefusal }, 403);
      server.ticket = { ...server.ticket, stage_id: body.stage_id };
      return json(server.ticket);
    }
    if (path === TICKET && method === "PATCH" && body.priority) {
      // The server's rule: only a Manager changes priority, except raising it to Urgent.
      if (server.permissionLevel < LEVEL_MANAGE && body.priority !== 1)
        return json({ detail: "Only a Manager can change a task's priority." }, 403);
      server.ticket = { ...server.ticket, priority: body.priority };
      return json(server.ticket);
    }
    return json({ detail: `Unexpected ${method} ${path}` }, 404);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  resetTaskFocusForTesting();
});

function mount(children: ReactNode, entry = "/c/conv_1", seed?: (client: QueryClient) => void) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  seed?.(client);
  return render(
    <QueryClientProvider client={client}>
      <CapabilitiesProvider info={{ ...FALLBACK_SERVER_INFO, features: { factory: true } }}>
        <TooltipProvider>
          <MemoryRouter initialEntries={[entry]}>{children}</MemoryRouter>
        </TooltipProvider>
      </CapabilitiesProvider>
    </QueryClientProvider>,
  );
}

it("opens the task as its ticket panel, with Omni as its assignee and the actor in its activity", async () => {
  const onBack = vi.fn();
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={onBack} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  // The agent's roles are its internals: Omni has the task, and did what its sessions did.
  expect(await within(panel).findByTestId("factory-ticket-agent-assignee")).toHaveTextContent(
    "Omni",
  );
  const entry = await screen.findByText("Opened both pull requests.");
  const row = entry.closest("[data-testid=factory-ticket-event]") as HTMLElement;
  expect(row).toHaveTextContent(/^Omni/);
  expect(within(row).queryByRole("img", { name: "Agent" })).toBeNull();
  expect(panel).not.toHaveTextContent("Builder");
  expect(panel).not.toHaveTextContent("Roles and sessions");
  // The panel's own words: a description, never a brief or sub-tasks.
  expect(within(panel).getByText("retries are idempotent.", { exact: false })).toBeInTheDocument();
  expect(panel).not.toHaveTextContent(/brief|milestone/i);
  expect(screen.getByTestId("factory-ticket-latest-update")).toHaveTextContent(
    "PR #42 is waiting on your approval.",
  );
  expect(screen.getByTestId("factory-ticket-target-date").textContent).toBe(
    shortDay(new Date(2027, 0, 9)),
  );
  const pullRequests = await screen.findByRole("region", { name: "Pull requests" });
  await waitFor(() => expect(within(pullRequests).getAllByRole("link")).toHaveLength(2));
  // A chat has no board around the panel: one way back, to its tasks.
  expect(screen.queryByRole("button", { name: "Close ticket" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Expand ticket" })).toBeNull();
  await userEvent.click(screen.getByTestId("factory-ticket-back"));
  expect(onBack).toHaveBeenCalledOnce();
});

it("names each person once, leaving out rows that would only say you again", async () => {
  server.ticket = {
    ...server.ticket,
    requested_by: VIEWER,
    owner_id: VIEWER,
    escalation: { person: VIEWER, has_access: true, escalates_to: VIEWER },
  };
  const { unmount } = mount(
    <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />,
  );
  const panel = await screen.findByTestId("factory-ticket-panel");
  expect(await within(panel).findByText("Assignee")).toBeVisible();
  expect(within(panel).queryByText("Requested by")).toBeNull();
  expect(within(panel).queryByText("Owner")).toBeNull();
  expect(within(panel).queryByText("Escalates to")).toBeNull();
  unmount();
  // A Manager who can hand the task off keeps the Owner row, where they do it.
  server.ownerHandoffs = true;
  const manager = mount(
    <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />,
  );
  const managed = await screen.findByTestId("factory-ticket-panel");
  expect(await within(managed).findByRole("button", { name: "Ticket owner" })).toBeVisible();
  expect(within(managed).queryByText("Requested by")).toBeNull();
  manager.unmount();
  server.ownerHandoffs = false;
  server.permissionLevel = LEVEL_EDIT;
  // Someone else's name is news, so it stays.
  server.ticket = {
    ...server.ticket,
    requested_by: "grace@example.com",
    owner_id: "grace@example.com",
    escalation: { person: "grace@example.com", has_access: true, escalates_to: null },
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
  const again = await screen.findByTestId("factory-ticket-panel");
  expect(await within(again).findByText("Requested by")).toBeVisible();
  expect(within(again).getByText("Owner")).toBeVisible();
  expect(within(again).getByText("Escalates to")).toBeVisible();
});

it("says the task in its activity, and leaves out the agent's notes to its team but not a result sent back", async () => {
  server.events = [
    {
      id: "event-created",
      position: 1,
      kind: "created",
      user_id: VIEWER,
      session_id: null,
      payload: {},
      created_at: FILED_AT,
    },
    {
      ...event(2, "Routed: created the KPI fixer role and filed T-2 under this task."),
      payload: {
        text: "Routed: created the KPI fixer role and filed T-2 under this task.",
        audience: "agents",
      },
    },
    event(3, "Started on it: I'm opening your dashboard."),
    {
      ...event(4, "Reports finished the request filed for this task."),
      session_id: null,
      payload: {
        text: "Reports finished the request filed for this task.",
        audience: "agents",
        system_actor: "filed-request",
      },
    },
  ];
  server.ticket = { ...server.ticket, last_position: 4 };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  expect(
    await within(panel).findByText("Started on it: I'm opening your dashboard."),
  ).toBeVisible();
  expect(within(panel).getByText(/created the task/)).toBeVisible();
  expect(within(panel).getByText(/Reports finished the request filed/)).toBeVisible();
  expect(panel).not.toHaveTextContent("Routed");
  expect(panel).not.toHaveTextContent("KPI fixer role");
  expect(panel).not.toHaveTextContent(/agent note/);
  expect(panel).not.toHaveTextContent("filed the ticket");
});

it("puts each section's actions at the right of its header, as the panel's other sections do", async () => {
  server.permissionLevel = LEVEL_EDIT;
  server.ticket = { ...server.ticket, description: "" };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
  const headerOf = (section: HTMLElement) =>
    within(section).getByRole("heading").parentElement as HTMLElement;
  const files = await screen.findByRole("region", { name: "Files it made" });
  expect(within(headerOf(files)).getByRole("button", { name: /Upload file/ })).toBeVisible();
  expect(within(headerOf(files)).getByRole("button", { name: /Add link/ })).toBeVisible();
  const description = screen.getByRole("region", { name: "Description" });
  expect(
    within(headerOf(description)).getByRole("button", { name: /Add description/ }),
  ).toBeVisible();
  // The empty body says so, rather than holding a second button.
  expect(within(screen.getByTestId("factory-ticket-description")).queryByRole("button")).toBeNull();
});

it("shows a task tagged in Slack as requested via Slack, linked to its thread", async () => {
  const thread = "https://chat.example.test/archives/C1/p1700000000000100";
  server.ticket = {
    ...server.ticket,
    labels: [
      ...server.ticket.labels,
      { key: VIA_SLACK_LABEL, value: "slack" },
      { key: SLACK_THREAD_LABEL, value: thread },
    ],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  const requester = (await within(panel).findByText("Requested by")).nextElementSibling;
  expect(requester).toHaveTextContent(/via Slack$/);
  const link = within(requester as HTMLElement).getByRole("link", { name: "Slack" });
  expect(link).toHaveAttribute("href", thread);
  expect(link).toHaveAttribute("rel", "noopener noreferrer");
  // The bookkeeping labels stay off the labels row.
  expect(panel).not.toHaveTextContent(VIA_SLACK_LABEL);
  expect(panel).not.toHaveTextContent(SLACK_THREAD_LABEL);
});

it("shows where the task came from after Updated, with its quote and a link to it", async () => {
  const thread = "https://chat.example.test/archives/C1/p1700000000000200";
  server.ticket = {
    ...server.ticket,
    labels: [
      ...server.ticket.labels,
      { key: "task-source", value: "slack" },
      {
        key: "task-source-meta",
        value: JSON.stringify({
          name: "Slack",
          where: "#deploys",
          who: "Sam",
          when: Math.floor(Date.now() / 1000) - 3 * 3600,
        }),
      },
      { key: "task-source-url", value: thread },
      { key: "task-source-quote", value: "Can someone look at the failing deploy?" },
    ],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  const row = await within(panel).findByTestId("task-detail-source");
  expect(within(row).getByText("Source").tagName).toBe("DT");
  const updated = within(panel).getByText("Updated").parentElement as HTMLElement;
  expect(updated.compareDocumentPosition(row) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(within(row).getByTestId("task-detail-source-where")).toHaveTextContent(
    /^Slack · #deploys$/,
  );
  expect(within(row).getByTestId("task-detail-source-who")).toHaveTextContent(/^Sam$/);
  expect(within(row).getByTestId("task-detail-source-when")).toHaveTextContent(/^3 hours ago$/);
  expect(row.querySelector("[data-source-kind='slack'] svg")).not.toBeNull();
  const quote = within(row).getByTestId("task-detail-source-quote");
  expect(quote).toHaveTextContent("Can someone look at the failing deploy?");
  expect(quote).toHaveClass("line-clamp-4", "border-l-2");
  const open = within(row).getByRole("link", { name: "Open in Slack" });
  expect(open).toHaveAttribute("href", thread);
  expect(open).toHaveAttribute("target", "_blank");
  expect(open.getAttribute("rel")).toContain("noopener");
  // The labels it's read from aren't shown as labels.
  expect(panel).not.toHaveTextContent("task-source");
});

it("shows no Source row for a task filed before sources were kept", async () => {
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  await within(panel).findByText("Updated");
  expect(within(panel).queryByTestId("task-detail-source")).toBeNull();
  expect(within(panel).queryByText("Source")).toBeNull();
});

it("expands each pull request to its changed files, and lists the files it made after them", async () => {
  server.madeFiles = [
    {
      id: "retry-report",
      filename: "retry-report.md",
      title: "Retry report",
      description: "",
      kind: "upload",
      content_type: "text/markdown",
      bytes: 120,
      created_at: 0,
      ticket_id: TICKET_ID,
      folder: "",
      user_id: null,
      session_id: "conv_builder",
      url: `${PROJECT}/files/retry-report/content`,
    },
  ];
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const pullRequests = await screen.findByRole("region", { name: "Pull requests" });
  const first = await within(pullRequests).findByRole("button", {
    name: "Changed files in example/repo #41",
  });
  const second = within(pullRequests).getByRole("button", {
    name: "Changed files in example/repo #42",
  });
  // Nothing is read from GitHub until a pull request is opened.
  expect(server.fileReads).toEqual([]);
  expect(first).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(first);
  expect(first).toHaveAttribute("aria-expanded", "true");
  const firstFiles = await within(pullRequests).findByRole("list", { name: "Changed files" });
  expect(document.getElementById(first.getAttribute("aria-controls")!)).toContainElement(
    firstFiles,
  );
  const rows = within(firstFiles).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent(/Modified\s*pay\/retry\.py\s*\+12 −3$/);
  expect(rows[1]).toHaveTextContent(/Renamed\s*pay\/keys\.py → pay\/idempotency\.py/);
  await userEvent.click(second);
  await waitFor(() =>
    expect(within(pullRequests).getAllByRole("list", { name: "Changed files" })).toHaveLength(2),
  );
  expect(within(pullRequests).getByText("tests/test_retry.py")).toBeVisible();
  expect(server.fileReads).toEqual([PULL_REQUESTS[0], PULL_REQUESTS[1]]);
  // Closing one leaves the other open.
  await userEvent.click(first);
  expect(within(pullRequests).getAllByRole("list", { name: "Changed files" })).toHaveLength(1);
  // The task's attachments are what its agent made, right after its pull requests.
  const made = await screen.findByRole("region", { name: "Files it made" });
  expect(await within(made).findByText("Retry report")).toBeVisible();
  expect(screen.queryByRole("region", { name: "Attachments" })).toBeNull();
  expect(
    pullRequests.compareDocumentPosition(made) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

it("keeps the way back to the tasks while the task can't load", async () => {
  server.settingsFail = true;
  const onBack = vi.fn();
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={onBack} />);
  expect(await screen.findByText(/Couldn’t load this task/, {}, { timeout: 5000 })).toBeVisible();
  await userEvent.click(screen.getByTestId("factory-ticket-back"));
  expect(onBack).toHaveBeenCalledOnce();
});

it("keeps the assignee picker on a task that isn't on an agent's board", async () => {
  server.onAgentBoard = false;
  server.ticket = { ...server.ticket, ask: null };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  expect(await within(panel).findByTestId("factory-ticket-assignee")).toHaveTextContent(
    "role_builder",
  );
  expect(within(panel).queryByTestId("factory-ticket-agent-assignee")).toBeNull();
  expect(screen.queryByTestId("factory-ticket-latest-update")).toBeNull();
  // Still in a chat, so the board's roles and sessions stay out of it.
  expect(panel).not.toHaveTextContent("Roles and sessions");
});

it("leaves the task's progress posts out of its activity, showing it as the latest update", async () => {
  const progress = "1 of 2 sub-tasks done. Next: “Released”.";
  server.ticket = { ...server.ticket, ask: null, latest_update: progress };
  server.events = [
    event(1, "Opened both pull requests."),
    {
      ...event(2, ""),
      kind: "execution",
      user_id: null,
      session_id: null,
      payload: { text: progress, task_progress: { done: 1, total: 2 } },
    },
  ];
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByText("Opened both pull requests.")).toBeInTheDocument();
  expect(screen.getByTestId("factory-ticket-latest-update")).toHaveTextContent(progress);
  expect(screen.getAllByText(progress)).toHaveLength(1);
  expect(screen.queryByText("Work update")).toBeNull();
});

it("leaves out a role the board restarted that runs again, and keeps a restart that failed", async () => {
  const revived = "The back office wasn't running, so it was started again.";
  const flagged = "The back office couldn't be started: it stopped at once.";
  server.ticket = { ...server.ticket, ask: null, latest_update: null };
  const watchLine = (position: number, payload: Record<string, unknown>) => ({
    ...event(position, ""),
    kind: "execution",
    session_id: null,
    system: true,
    payload: { system_actor: "failure-watch", failure_watch: { kind: "revive" }, ...payload },
  });
  server.events = [
    event(1, "Opened both pull requests."),
    watchLine(2, { text: revived, audience: "agents" }),
    watchLine(3, { text: flagged }),
  ];
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByText("Opened both pull requests.")).toBeInTheDocument();
  expect(screen.getByText(flagged)).toBeInTheDocument();
  expect(screen.queryByText(revived)).toBeNull();
});

const ROUTING_LABEL_KEYS = [
  "stuck-via",
  "stuck-urgent",
  "omni-via-task",
  "omni-hand-off-ref",
  "cancelled-with",
];

it("hides the board's routing labels in the agent's chat and keeps the person's", async () => {
  server.ticket = {
    ...server.ticket,
    labels: [
      ...server.ticket.labels,
      ...ROUTING_LABEL_KEYS.map((key) => ({ key, value: "p1:t2" })),
      { key: "category", value: "Reviews" },
    ],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const labels = await screen.findByTestId("factory-ticket-labels");
  expect(labels).toHaveTextContent("category: Reviews");
  const panel = screen.getByTestId("factory-ticket-panel");
  for (const key of ROUTING_LABEL_KEYS) expect(panel).not.toHaveTextContent(key);
});

it("shows the project a task was realized through by name, linked, without its id chip", async () => {
  server.ticket = {
    ...server.ticket,
    labels: [...server.ticket.labels, { key: "project", value: TASK_PROJECT.id }],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const link = await screen.findByTestId("factory-ticket-task-project");
  expect(link).toHaveTextContent("New build");
  expect(link.getAttribute("href")).toContain(TASK_PROJECT.id);
  const panel = screen.getByTestId("factory-ticket-panel");
  expect(panel).not.toHaveTextContent(TASK_PROJECT.id);
  expect(panel).not.toHaveTextContent("project:");
});

it("names no project whose config doesn't name the task back", async () => {
  server.ticket = {
    ...server.ticket,
    labels: [...server.ticket.labels, { key: "project", value: TASK_PROJECT.id }],
  };
  const elsewhere = { omni_task: { board: PROJECT_ID, ticket_id: "other" } };
  const saved = TASK_PROJECT.config;
  TASK_PROJECT.config = elsewhere;
  taskProjectReads = 0;
  try {
    mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
    expect(await screen.findByText("Opened both pull requests.")).toBeInTheDocument();
    await waitFor(() => expect(taskProjectReads).toBeGreaterThan(0));
    await act(async () => {});
    expect(screen.queryByTestId("factory-ticket-task-project")).toBeNull();
    expect(screen.getByTestId("factory-ticket-panel")).not.toHaveTextContent(TASK_PROJECT.id);
  } finally {
    TASK_PROJECT.config = saved;
  }
});

it.each(["Updated the ticket", "Moved to Some Old Stage"])(
  "shows no latest update when the only one is the board's bookkeeping (%s)",
  async (update) => {
    server.ticket = { ...server.ticket, ask: null, latest_update: update };
    mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
    expect(await screen.findByText("Opened both pull requests.")).toBeInTheDocument();
    expect(screen.queryByTestId("factory-ticket-latest-update")).toBeNull();
    expect(screen.queryByText(update)).toBeNull();
  },
);

it("clamps a real latest update to two lines and keeps its full text", async () => {
  server.ticket = { ...server.ticket, ask: null, latest_update: "Opened the retry fix as #42." };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const update = await screen.findByTestId("factory-ticket-latest-update");
  expect(update).toHaveTextContent("Opened the retry fix as #42.");
  expect(update).toHaveClass("line-clamp-2");
  expect(update).toHaveAttribute("title", "Opened the retry fix as #42.");
});

it("tells the requester of an agent's task how long it stalled, without the board's roles or wording", async () => {
  server.ticket = { ...server.ticket, ask: null };
  const scan =
    "Automatic board check: the board stall scanner wrote this message. " +
    "The project owner did not write this message.\n" +
    '"Ship the payments retry" has stalled for 120 minutes. Assignee: Lead; stage: Building. ' +
    "Please check the work and decide the next step.";
  server.events = [
    {
      ...event(1, ""),
      kind: "execution",
      user_id: null,
      session_id: null,
      system: true,
      payload: { text: scan, system_actor: "board-stall-scanner" },
    } as TicketEvent,
    {
      ...event(2, "Ran the retry suite."),
      session_id: null,
      user_id: null,
    },
  ];
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByText("No progress for 2h. Omni is checking on it.")).toBeVisible();
  const panel = screen.getByTestId("task-detail");
  expect(panel).not.toHaveTextContent("Assignee: Lead");
  expect(panel).not.toHaveTextContent("stall scanner");
  expect(panel).not.toHaveTextContent("Automatic board check");
  expect(panel).toHaveTextContent("Work update");
});

it("shows a spend-limit notice as a system note: no label, no cost, named for the system", async () => {
  server.ticket = {
    ...server.ticket,
    title: "This agent is near its monthly spend limit",
    labels: [
      { key: "omni-task", value: "" },
      { key: "omni-budget", value: "2026-12:400000" },
    ],
    ask: {
      reason: "question",
      question: "Raise the limit, or let new work wait until next month?",
      responders: [VIEWER],
    },
  };
  server.events = [
    {
      id: "event-created",
      position: 1,
      kind: "created",
      user_id: null,
      session_id: null,
      system: true,
      payload: {},
      created_at: FILED_AT,
    },
  ];
  server.ticket = { ...server.ticket, last_position: 1 };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  const created = await within(panel).findByText(/created the task/);
  expect(created.closest("[data-testid=factory-ticket-event]")).toHaveTextContent(
    /^Omnigent created the task/,
  );
  expect(panel).not.toHaveTextContent("You created");
  expect(panel).not.toHaveTextContent("omni-budget");
  // A notice spends nothing, so it has no cost row, not even $0. Its one spend read is
  // for the ask's amounts line.
  await act(async () => {
    await new Promise((resolve) => {
      setTimeout(resolve, 20);
    });
  });
  expect(server.spendReads).toBe(1);
  expect(within(panel).queryByTestId("factory-ticket-task-cost")).toBeNull();
});

it("rewords a progress brief stored before sub-tasks had their name", async () => {
  server.ticket = {
    ...server.ticket,
    ask: null,
    latest_update: "0 of 2 sub-tasks done. Next: “Fix merged”.",
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByTestId("factory-ticket-latest-update")).toHaveTextContent(
    "0 of 2 sub-tasks done. Next: “Fix merged”.",
  );
  expect(document.body).not.toHaveTextContent(/milestone/i);
});

it("names the task by its title alone, with every section headed alike", async () => {
  server.permissionLevel = LEVEL_EDIT;
  server.ticket = { ...server.ticket, number: 17 };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  const subtasks = await within(panel).findByRole("region", { name: "Sub-tasks" });
  expect(await within(subtasks).findByTestId("task-subtasks-empty")).toHaveTextContent(
    "No sub-tasks yet.",
  );
  expect(within(panel).queryByRole("button", { name: "Copy T-17" })).toBeNull();
  const headings = within(panel).getAllByRole("heading", { level: 3 });
  expect(headings.map((heading) => heading.textContent)).toEqual(
    expect.arrayContaining(["Description", "Sub-tasks", "Activity"]),
  );
  for (const heading of headings) expect(heading).toHaveClass(TICKET_SECTION_HEADING_CLASS);
});

it("skips the target date row for a task without one", async () => {
  server.ticket = {
    ...server.ticket,
    labels: server.ticket.labels.filter((label) => label.key !== TARGET_DATE_LABEL),
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByTestId("factory-ticket-agent-assignee")).toBeInTheDocument();
  expect(screen.queryByTestId("factory-ticket-target-date")).toBeNull();
  expect(TARGET_DATE_LABEL).toBe("target-date");
});

it("maps every stage and ask to the four task states", () => {
  const active: FactoryStage = { id: "build", name: "Build" };
  const done: FactoryStage = { id: "done", name: "Done", is_complete: true, outcome: "done" };
  const legacyDone: FactoryStage = { id: "done", name: "Done", is_complete: true };
  const cancelled: FactoryStage = {
    id: "x",
    name: "Dropped",
    is_complete: true,
    outcome: "cancelled",
  };
  const asked: Pick<Ticket, "ask"> = {
    ask: { reason: "question", question: "OK?", responders: [VIEWER] },
  };
  expect(taskState({}, active, VIEWER)).toBe("In progress");
  expect(taskState({}, done, VIEWER)).toBe("Done");
  expect(taskState({}, legacyDone, VIEWER)).toBe("Done");
  expect(taskState({}, cancelled, VIEWER)).toBe("Canceled");
  expect(taskState(asked, active, VIEWER)).toBe("Waiting on you");
  // Someone else's question doesn't wait on this viewer, and nobody's signed in waits on no one.
  expect(taskState(asked, active, "bob@example.com")).toBe("In progress");
  expect(taskState(asked, active, null)).toBe("In progress");
  // Stages not loaded yet: a recorded finish is Done, anything else in progress.
  expect(taskState({ completed_at: 1 }, undefined, VIEWER)).toBe("Done");
  expect(taskState({}, undefined, VIEWER)).toBe("In progress");
});

it("formats an ISO target day as a short date and leaves other values as written", () => {
  expect(formatTargetDate("2027-01-08")).toBe(shortDay(new Date(2027, 0, 8)));
  expect(formatTargetDate("next week")).toBe("next week");
  expect(formatTargetDate("2027-02-30")).toBe("2027-02-30");
  expect(formatTargetDate("2027-13-01")).toBe("2027-13-01");
});

it("posts a comment for the agent into the activity", async () => {
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const box = await screen.findByPlaceholderText("Add a comment for Omni…");
  await userEvent.type(box, "Hold the first one until Monday.");
  await userEvent.click(screen.getByRole("button", { name: "Comment" }));
  expect(await screen.findByText("Hold the first one until Monday.")).toBeInTheDocument();
  expect(server.comments).toEqual(["Hold the first one until Monday."]);
  await waitFor(() => expect(box).toHaveValue(""));
});

it("links the task's sessions for Managers only, once it has one", async () => {
  const manager = mount(
    <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />,
  );
  expect(await screen.findByTestId("factory-ticket-sessions-link")).toHaveAttribute(
    "href",
    `/projects/${PROJECT_ID}/T-17`,
  );
  manager.unmount();
  server.sessions = [];
  const noSessions = mount(
    <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />,
  );
  expect(await screen.findByText("Opened both pull requests.")).toBeInTheDocument();
  expect(screen.queryByTestId("factory-ticket-sessions-link")).toBeNull();
  expect(document.body).not.toHaveTextContent("(Managers)");
  noSessions.unmount();
  server.sessions = [{ session_id: "conv_builder" }];
  server.permissionLevel = LEVEL_EDIT;
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByPlaceholderText("Add a comment for Omni…")).toBeInTheDocument();
  expect(screen.queryByTestId("factory-ticket-sessions-link")).toBeNull();
  // Requesters still read the activity log.
  expect(await screen.findByText("Opened both pull requests.")).toBeInTheDocument();
});

it("shows the focused task in the tray, opens its detail, and × ends the focus", async () => {
  mount(<TaskComposerTray conversationId="conv_1" />);
  expect(screen.queryByTestId("composer-task-tray")).toBeNull();
  act(() =>
    openTask("conv_1", {
      projectId: PROJECT_ID,
      ticketId: TICKET_ID,
      number: 17,
      title: "Ship the payments retry",
    }),
  );
  const tray = screen.getByTestId("composer-task-tray");
  expect(tray).toHaveTextContent("Chatting about");
  expect(tray).not.toHaveTextContent(/Chatting about T-/);
  expect(tray).toHaveTextContent("Ship the payments retry");
  await userEvent.click(within(tray).getByTestId("composer-task-tray-open"));
  const dialog = await screen.findByRole("dialog");
  expect(await within(dialog).findByTestId("factory-ticket-agent-assignee")).toHaveTextContent(
    "Omni",
  );
  // Back is the dialog's one close control, so nothing sits over the panel's header actions.
  expect(within(dialog).queryByRole("button", { name: "Close" })).toBeNull();
  await userEvent.click(within(dialog).getByTestId("factory-ticket-back"));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  await userEvent.click(screen.getByRole("button", { name: "Stop chatting about this task" }));
  expect(screen.queryByTestId("composer-task-tray")).toBeNull();
  expect(getFocusedTask("conv_1")).toBeNull();
});

it("keeps the label whole and leaves the full title on hover when the tray is narrow", () => {
  mount(<TaskComposerTray conversationId="conv_1" />);
  act(() =>
    openTask("conv_1", {
      projectId: PROJECT_ID,
      ticketId: TICKET_ID,
      number: 13,
      title: "UX test: sign-up flow across every device size",
    }),
  );
  const tray = screen.getByTestId("composer-task-tray");
  const open = within(tray).getByTestId("composer-task-tray-open");
  expect(open).toHaveAttribute("title", "UX test: sign-up flow across every device size");
  // The title is the one part that gives way; the number and its label never truncate.
  expect(open).toHaveClass("min-w-0", "truncate");
  const label = open.previousElementSibling;
  expect(label).toHaveTextContent("Chatting about");
  expect(label).toHaveClass("shrink-0", "whitespace-nowrap");
  expect(label).not.toHaveClass("truncate");
});

function DetailShown() {
  return <output aria-label="Detail shown">{String(useTaskDetailShown("conv_1"))}</output>;
}

function mountAgentThreadTray() {
  mount(
    <>
      <TaskComposerTray conversationId="conv_1" />
      <DetailShown />
    </>,
    "/c/conv_1",
    (client) =>
      client.setQueryData(["session", "conv_1"], {
        id: "conv_1",
        labels: { [OMNI_AGENT_THREAD_LABEL]: "p-agent" },
      }),
  );
  act(() =>
    openTask("conv_1", {
      projectId: PROJECT_ID,
      ticketId: TICKET_ID,
      number: 17,
      title: "Ship the payments retry",
    }),
  );
}

function setDesktopLayout(desktop: boolean) {
  vi.stubGlobal(
    "matchMedia",
    (query: string) =>
      ({
        matches: desktop === query.includes("min-width"),
        media: query,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
        addListener: () => undefined,
        removeListener: () => undefined,
        onchange: null,
        dispatchEvent: () => false,
      }) as MediaQueryList,
  );
}

it("in a chat with an agent, the tray opens the task in the Tasks panel, not over the chat", async () => {
  setDesktopLayout(true);
  mountAgentThreadTray();
  await userEvent.click(screen.getByTestId("composer-task-tray-open"));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByLabelText("Detail shown")).toHaveTextContent("true");
  expect(useSessionTasksActions.getState().tasksTabToOpen).toBe("conv_1");
  // Ending the focus also closes the detail.
  await userEvent.click(screen.getByRole("button", { name: "Stop chatting about this task" }));
  expect(screen.getByLabelText("Detail shown")).toHaveTextContent("false");
});

it("on a phone, the tray opens an agent chat's task over the chat", async () => {
  setDesktopLayout(false);
  mountAgentThreadTray();
  await userEvent.click(screen.getByTestId("composer-task-tray-open"));
  const dialog = await screen.findByRole("dialog");
  expect(await within(dialog).findByTestId("factory-ticket-agent-assignee")).toHaveTextContent(
    "Omni",
  );
  expect(screen.getByLabelText("Detail shown")).toHaveTextContent("true");
});

function LinkedChat() {
  useTaskFocusLink("conv_1");
  return <output aria-label="Search">{useLocation().search}</output>;
}

it("focuses the chat on the task a link names, then drops the parameter", async () => {
  mount(<LinkedChat />, `/c/conv_1?task=${PROJECT_ID}:${TICKET_ID}&x=1`);
  await waitFor(() =>
    expect(getFocusedTask("conv_1")).toEqual({
      projectId: PROJECT_ID,
      ticketId: TICKET_ID,
      number: 17,
      title: "Ship the payments retry",
    }),
  );
  await waitFor(() => expect(screen.getByLabelText("Search")).toHaveTextContent("?x=1"));
});

it("drops a link to a task the viewer can't read without focusing", async () => {
  mount(<LinkedChat />, `/c/conv_1?task=${PROJECT_ID}:missing`);
  await waitFor(() => expect(screen.getByLabelText("Search")).toHaveTextContent(/^$/));
  expect(getFocusedTask("conv_1")).toBeNull();
});

it("calls a canceled sub-task Canceled, as its task's lane does", async () => {
  server.ticket = { ...server.ticket, ask: null };
  server.subtasks = {
    task_id: TICKET_ID,
    progress: { done: 0, total: 1, state: "done" },
    data: [subtask("m1", "Old plan", { status: "dropped" })],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByTestId("task-subtask-status-m1")).toHaveTextContent("Canceled");
});

it("previews only a waiting sub-task's question, clamped to 3 lines", async () => {
  server.ticket = { ...server.ticket, ask: null };
  const context = "Your two local checkouts have unpushed work.";
  const question =
    "Should I stash it and rebase both onto main before I start, or leave them as they are " +
    "and work in a fresh worktree?";
  server.subtasks = {
    task_id: TICKET_ID,
    progress: { done: 0, total: 1, state: "waiting" },
    data: [
      subtask("m1", "Checkouts ready", {
        status: "waiting",
        needs_you: true,
        question: `${context} ${question} Waiting: the rebase. Meanwhile: I'll read the tests.`,
        project_id: "agent2",
      }),
    ],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const preview = await screen.findByTestId("task-subtask-question");
  // As on the Tasks row: the question itself, without its lead-in or "Waiting: … Meanwhile: …".
  expect(preview).toHaveTextContent(question);
  expect(preview).not.toHaveTextContent(/unpushed work|Waiting:|Meanwhile:/);
  // A long question ends in the app's line clamp, with its ellipsis, not mid-word.
  expect(preview).toHaveClass("line-clamp-3", "wrap-anywhere");
});

it("lists the task's sub-tasks, adds one by title with +, and moves, drops and opens them", async () => {
  server.ticket = { ...server.ticket, ask: null };
  server.subtasks = {
    task_id: TICKET_ID,
    progress: { done: 1, total: 3, state: "waiting" },
    data: [
      subtask("m1", "Fix merged", { status: "done" }),
      subtask("m2", "Released", {
        status: "waiting",
        needs_you: true,
        question: "Ship on Friday?",
        project_id: "agent2",
        number: 21,
      }),
      subtask("m3", "Outcome confirmed", { target_date: "2027-01-20" }),
    ],
  };
  const onOpenTask = vi.fn();
  mount(
    <TaskDetail
      projectId={PROJECT_ID}
      ticketId={TICKET_ID}
      onBack={() => undefined}
      onOpenTask={onOpenTask}
    />,
  );
  const subtasks = await screen.findByRole("region", { name: "Sub-tasks" });
  expect(await within(subtasks).findByTestId("task-subtasks-progress")).toHaveTextContent(
    "1 of 3 done",
  );
  expect(screen.getByTestId("task-subtask-status-m2")).toHaveTextContent("Waiting on you");
  expect(screen.getByText("Ship on Friday?")).toBeInTheDocument();
  // A sub-task's date is set on the sub-task, so adding one asks for its title alone.
  expect(within(subtasks).queryByRole("textbox")).toBeNull();

  const user = userEvent.setup();
  await user.click(within(subtasks).getByRole("button", { name: "Add sub-task" }));
  expect(within(subtasks).queryByLabelText("Target date")).toBeNull();
  await user.type(screen.getByRole("textbox", { name: "New sub-task" }), "Docs updated{Enter}");
  await user.click(screen.getByRole("button", { name: "Move “Outcome confirmed” up" }));
  await user.click(screen.getByRole("button", { name: "Drop “Released”" }));
  await user.type(screen.getByRole("textbox", { name: "Why drop it?" }), "Shipped elsewhere");
  await user.click(screen.getByRole("button", { name: "Drop" }));

  await waitFor(() => expect(server.subtaskWrites).toHaveLength(3));
  const base = `${TICKET}/sub-tasks`;
  expect(server.subtaskWrites).toEqual([
    { method: "POST", path: base, body: { title: "Docs updated" } },
    {
      method: "POST",
      path: `${base}/move`,
      body: { child_ticket_id: "m3", child_project_id: PROJECT_ID, position: 1 },
    },
    {
      method: "POST",
      path: `${base}/drop`,
      body: { child_ticket_id: "m2", child_project_id: "agent2", reason: "Shipped elsewhere" },
    },
  ]);
  // A sub-task opens in the detail's place, so the chat focuses on it.
  await user.click(within(subtasks).getByRole("button", { name: /^T-21\s*Released$/ }));
  expect(onOpenTask).toHaveBeenCalledWith({
    projectId: "agent2",
    ticketId: "m2",
    number: 21,
    title: "Released",
  });
});

it("opens a related ticket in the detail's place, as a sub-task row opens", async () => {
  server.ticket = { ...server.ticket, ask: null, related_ids: ["r1"] };
  server.related = [
    {
      ...ticket(),
      id: "r1",
      project_id: "agent2",
      number: 31,
      title: "Related fix",
      stage_name: "Review",
      ask: null,
    },
  ];
  const onOpenTask = vi.fn();
  mount(
    <TaskDetail
      projectId={PROJECT_ID}
      ticketId={TICKET_ID}
      onBack={() => undefined}
      onOpenTask={onOpenTask}
    />,
  );
  const section = await screen.findByRole("region", { name: "Related tickets" });
  expect(within(section).queryByRole("link")).toBeNull();
  expect(within(section).getByTestId("related-ticket-status-r1")).toHaveTextContent("Review");
  await userEvent
    .setup()
    .click(within(section).getByRole("button", { name: /^T-31\s*Related fix$/ }));
  expect(onOpenTask).toHaveBeenCalledWith({
    projectId: "agent2",
    ticketId: "r1",
    number: 31,
    title: "Related fix",
  });
});

const LONG_SUBTASK_QUESTION =
  "Should the retry worker keep the old idempotency keys for a week after the migration, " +
  "so in-flight payments that started before it still deduplicate, or drop them at once " +
  "and accept a short window of possible double charges?";

function askingSubtask(): Ticket {
  return {
    ...ticket(),
    id: "m2",
    number: 21,
    title: "Released",
    ask: {
      reason: "question",
      question: LONG_SUBTASK_QUESTION,
      responders: [VIEWER],
      options: ["Keep them a week", "Drop them now"],
    },
  };
}

function withAskingSubtask() {
  server.subtasks = {
    task_id: TICKET_ID,
    progress: { done: 0, total: 2, state: "waiting" },
    data: [
      subtask("m1", "Fix merged", { status: "in_progress" }),
      subtask("m2", "Released", {
        status: "waiting",
        needs_you: true,
        question: LONG_SUBTASK_QUESTION,
        project_id: "agent2",
        number: 21,
      }),
    ],
  };
  server.subtaskTickets = { "/v1/projects/agent2/tickets/m2": askingSubtask() };
  server.subtaskBoardLevels = { agent2: LEVEL_EDIT };
}

it("shows a sub-task's question in full on a task that asks nothing itself, and answers the sub-task", async () => {
  server.ticket = { ...server.ticket, ask: null };
  withAskingSubtask();
  const onOpenTask = vi.fn();
  mount(
    <TaskDetail
      projectId={PROJECT_ID}
      ticketId={TICKET_ID}
      onBack={() => undefined}
      onOpenTask={onOpenTask}
    />,
  );
  const card = await screen.findByTestId("factory-ticket-decision");
  expect(card).toHaveAccessibleName("Question for you");
  expect(within(card).getByTestId("factory-ticket-decision-asked-on")).toHaveTextContent(
    "On sub-task T-21 Released",
  );
  expect(card).toHaveTextContent(LONG_SUBTASK_QUESTION);
  expect(within(card).queryByRole("button", { name: "Show more" })).toBeNull();

  const user = userEvent.setup();
  // A reply in the viewer's own words is written on the sub-task, so Reply opens it.
  await user.click(within(card).getByRole("button", { name: "Reply" }));
  expect(onOpenTask).toHaveBeenCalledWith({
    projectId: "agent2",
    ticketId: "m2",
    number: 21,
    title: "Released",
  });
  await user.click(within(card).getByRole("button", { name: "Drop them now" }));
  await waitFor(() =>
    expect(server.subtaskComments).toEqual([
      { path: "/v1/projects/agent2/tickets/m2/comments", text: "Decision: Drop them now" },
    ]),
  );
  expect(server.comments).toEqual([]);
  expect(await within(card).findByRole("status")).toHaveTextContent("Answer posted.");
});

it("tells a read-only responder to a sub-task's question that answering needs Editor", async () => {
  server.ticket = { ...server.ticket, ask: null };
  withAskingSubtask();
  server.subtaskBoardLevels = { agent2: LEVEL_READ };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const card = await screen.findByTestId("factory-ticket-decision");
  expect(card).toHaveTextContent("Answering needs Editor access to this project.");
  expect(within(card).queryByRole("button", { name: "Drop them now" })).toBeNull();
});

it("passes over a sub-task whose ask isn't a question for the viewer to a later one that is", async () => {
  server.ticket = { ...server.ticket, ask: null };
  withAskingSubtask();
  server.subtasks = {
    ...server.subtasks,
    data: [
      subtask("m0", "Signed off", { status: "waiting", needs_you: true, project_id: "agent2" }),
      subtask("m1", "Someone else's", {
        status: "waiting",
        needs_you: true,
        question: "Grace, which region?",
        project_id: "agent2",
      }),
      ...server.subtasks.data,
    ],
  };
  server.subtaskTickets = {
    ...server.subtaskTickets,
    "/v1/projects/agent2/tickets/m0": {
      ...askingSubtask(),
      id: "m0",
      ask: {
        reason: "approved",
        question: "Sign off the release?",
        deciders: ["grace@example.com"],
      },
    },
    "/v1/projects/agent2/tickets/m1": {
      ...askingSubtask(),
      id: "m1",
      ask: {
        reason: "question",
        question: "Grace, which region?",
        responders: ["grace@example.com"],
      },
    },
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const card = await screen.findByTestId("factory-ticket-decision");
  expect(card).toHaveTextContent(LONG_SUBTASK_QUESTION);
  expect(within(card).getByTestId("factory-ticket-decision-asked-on")).toHaveTextContent(
    "On sub-task T-21 Released",
  );
  expect(screen.getAllByTestId("factory-ticket-decision")).toHaveLength(1);
});

it("loads the whole raising comment of a sub-task's question cut at the stored limit", async () => {
  server.ticket = { ...server.ticket, ask: null };
  withAskingSubtask();
  const whole = `${"Keep the keys? ".repeat(40)}The end of the question.`;
  const stored = Array.from(whole).slice(0, 500).join("");
  const sub = askingSubtask();
  server.subtaskTickets = {
    "/v1/projects/agent2/tickets/m2": {
      ...sub,
      ask: { ...sub.ask!, question: stored, position: 4 },
    },
  };
  server.subtaskEvents = {
    "/v1/projects/agent2/tickets/m2": [
      { ...event(3, whole), payload: { text: whole, ask: true } },
      {
        ...event(4, ""),
        kind: "ask",
        payload: { reason: "question", question: stored, responders: [VIEWER] },
      },
    ],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const card = await screen.findByTestId("factory-ticket-decision");
  const user = userEvent.setup();
  await user.click(await within(card).findByRole("button", { name: "Show more" }));
  expect(card).toHaveTextContent("The end of the question.");
});

it("keeps the task's own question over a sub-task's", async () => {
  withAskingSubtask();
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const card = await screen.findByTestId("factory-ticket-decision");
  expect(card).toHaveTextContent("Approve #42?");
  expect(within(card).queryByTestId("factory-ticket-decision-asked-on")).toBeNull();
  expect(card).not.toHaveTextContent(LONG_SUBTASK_QUESTION);
  expect(screen.getAllByTestId("factory-ticket-decision")).toHaveLength(1);
});

function withAskingHandOff() {
  server.subtasks = {
    task_id: TICKET_ID,
    progress: null,
    data: [],
    hand_off_ask: {
      project_id: "agent2",
      ticket_id: "m2",
      number: 21,
      title: "Released",
      project_name: "Deploys",
    },
  };
  server.subtaskTickets = { "/v1/projects/agent2/tickets/m2": askingSubtask() };
  server.subtaskBoardLevels = { agent2: LEVEL_EDIT };
}

it("shows the question asked down a task's hand-off, naming its board, and answers it there", async () => {
  server.ticket = { ...server.ticket, ask: null };
  withAskingHandOff();
  const onOpenTask = vi.fn();
  mount(
    <TaskDetail
      projectId={PROJECT_ID}
      ticketId={TICKET_ID}
      onBack={() => undefined}
      onOpenTask={onOpenTask}
    />,
  );
  const card = await screen.findByTestId("factory-ticket-decision");
  expect(card).toHaveAccessibleName("Question for you");
  expect(within(card).getByTestId("factory-ticket-decision-asked-on")).toHaveTextContent(
    "On T-21 in Deploys: Released",
  );
  expect(card).toHaveTextContent(LONG_SUBTASK_QUESTION);

  const user = userEvent.setup();
  await user.click(within(card).getByRole("button", { name: "Reply" }));
  expect(onOpenTask).toHaveBeenCalledWith({
    projectId: "agent2",
    ticketId: "m2",
    number: 21,
    title: "Released",
  });
  await user.click(within(card).getByRole("button", { name: "Drop them now" }));
  await waitFor(() =>
    expect(server.subtaskComments).toEqual([
      { path: "/v1/projects/agent2/tickets/m2/comments", text: "Decision: Drop them now" },
    ]),
  );
  expect(server.comments).toEqual([]);
});

it("keeps a sub-task's question over one asked down the task's hand-off", async () => {
  server.ticket = { ...server.ticket, ask: null };
  withAskingSubtask();
  server.subtasks = {
    ...server.subtasks,
    hand_off_ask: {
      project_id: "agent3",
      ticket_id: "h1",
      number: 5,
      title: "Ship it",
      project_name: "Deploys",
    },
  };
  server.subtaskTickets = {
    ...server.subtaskTickets,
    "/v1/projects/agent3/tickets/h1": {
      ...askingSubtask(),
      id: "h1",
      ask: { reason: "question", question: "Which region?", responders: [VIEWER] },
    },
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const card = await screen.findByTestId("factory-ticket-decision");
  expect(within(card).getByTestId("factory-ticket-decision-asked-on")).toHaveTextContent(
    "On sub-task T-21 Released",
  );
  expect(screen.getAllByTestId("factory-ticket-decision")).toHaveLength(1);
});

it("shows sub-tasks read-only to a viewer who can't edit the task", async () => {
  server.permissionLevel = 1;
  server.subtasks = {
    task_id: TICKET_ID,
    progress: { done: 0, total: 1, state: "stuck" },
    data: [subtask("m1", "Fix merged", { status: "stuck" })],
  };
  server.ticket = { ...server.ticket, ask: null };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByTestId("task-subtask-m1")).toBeInTheDocument();
  // A stalled sub-task is a question for its requester, not a Stuck state.
  expect(screen.getByTestId("task-subtask-status-m1")).toHaveTextContent("In progress");
  expect(screen.queryByRole("button", { name: "Add sub-task" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Move “Fix merged” up" })).toBeNull();
  expect(screen.getByRole("button", { name: "Fix merged" })).toBeEnabled();
});

it("sets the priority from the detail, and an Editor may only raise it to Urgent", async () => {
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
  const picker = await screen.findByLabelText("Priority");
  expect(picker).toHaveTextContent("No priority");
  await userEvent.click(picker);
  await userEvent.click(await screen.findByRole("option", { name: "High" }));
  await waitFor(() => expect(server.ticket.priority).toBe(2));
  await waitFor(() => expect(screen.getByLabelText("Priority")).toHaveTextContent("High"));

  server.permissionLevel = LEVEL_EDIT;
  server.ticket = { ...server.ticket, priority: 0 };
  cleanupAndRemount();
  await userEvent.click(await screen.findByLabelText("Priority"));
  // Only raising it to Urgent is an Editor's to do, so the other levels can't be picked.
  expect(await screen.findByRole("option", { name: "Low" })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
  await userEvent.click(screen.getByRole("option", { name: "Urgent" }));
  await waitFor(() => expect(server.ticket.priority).toBe(1));
});

it("shows a reader the priority without a picker", async () => {
  server.permissionLevel = LEVEL_READ;
  server.ticket = { ...server.ticket, priority: 1 };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
  const field = await screen.findByTestId("ticket-priority");
  await waitFor(() => expect(field).toHaveTextContent("Urgent"));
  expect(screen.queryByLabelText("Priority")).toBeNull();
  expect(within(field).getByLabelText("Urgent")).toBeInTheDocument();
});

function cleanupAndRemount() {
  cleanup();
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={vi.fn()} />);
}

it("shows a question for the viewer as a sentence under the title and in the activity", async () => {
  const question = `@${VIEWER} Which color should the demo use?`;
  server.ticket = {
    ...server.ticket,
    latest_update: question,
    ask: { reason: "question", question, responders: [VIEWER] },
  };
  server.events = [
    { ...event(1, question), payload: { text: question, ask: true } },
    { ...event(2, ""), kind: "ask", payload: { reason: "question", question } },
  ];
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-latest-update")).toHaveTextContent(
      /^Which color should the demo use\?/,
    ),
  );
  const asked = await screen.findAllByText("Which color should the demo use?");
  expect(asked.length).toBeGreaterThan(0);
  expect(screen.getByTestId("factory-ticket-latest-update")).not.toHaveTextContent(`@${VIEWER}`);
});

it("reads the server's question brief without the viewer's address", async () => {
  const question = `@${VIEWER} Which color should the demo use?`;
  server.ticket = {
    ...server.ticket,
    latest_update: `Question: ${question}`,
    ask: { reason: "question", question, responders: [VIEWER] },
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-latest-update")).toHaveTextContent(
      /^Question: Which color should the demo use\?$/,
    ),
  );
});

it("reads the task's state as the Tasks page does, never its board stage", async () => {
  server.ticket = { ...server.ticket, ask: null };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  expect(await within(panel).findByTestId("factory-ticket-task-state")).toHaveTextContent(
    "In progress",
  );
  // The stage ("Build") and its picker are the agent's workings.
  expect(within(panel).queryByTestId("factory-ticket-stage")).toBeNull();
  expect(within(panel).queryByRole("combobox", { name: "Stage" })).toBeNull();
  expect(panel).not.toHaveTextContent("Build");
});

it("says To do when the Tasks list says nobody has picked the task up", async () => {
  server.ticket = { ...server.ticket, ask: null };
  server.started = false;
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-task-state")).toHaveTextContent("To do"),
  );
});

it("reads a To do task's picker as To do when no Tasks list has its row", async () => {
  // The ticket is in the board's first stage ("Build" in this fixture), where tasks wait.
  server.ticket = { ...server.ticket, ask: null };
  server.listOmits = true;
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const picker = await screen.findByRole("combobox", { name: "State" });
  expect(picker).toHaveTextContent("To do");
  expect(picker).not.toHaveTextContent("In progress");
});

const seedTasksPageRow = (client: QueryClient) =>
  client.setQueryData(globalTaskKeys.list("mine", 365), {
    truncated: false,
    projects: [],
    agents: [],
    data: [
      {
        id: TICKET_ID,
        project_id: PROJECT_ID,
        stage: { id: "in_progress", name: "Build", is_complete: false, outcome: null },
        needs_you: false,
        started: false,
        stuck: false,
        hand_off: { agent: "Builder", session_id: "conv_thread", started: false, since: 0 },
      },
    ],
  });

it("says To do from the Tasks page's row while the board's own list is still loading", async () => {
  server.ticket = { ...server.ticket, ask: null };
  server.onAgentBoard = true;
  server.boardListHangs = true;
  mount(
    <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />,
    undefined,
    seedTasksPageRow,
  );
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-task-state")).toHaveTextContent("To do"),
  );
});

it("trusts the ticket over a cached Tasks page row once the board's own list answers", async () => {
  // Past the board's first stage, so the ticket reads In progress and the cached row's To do loses.
  server.ticket = { ...server.ticket, ask: null, stage_id: "review" };
  server.onAgentBoard = true;
  server.boardListOmits = true;
  mount(
    <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />,
    undefined,
    seedTasksPageRow,
  );
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-task-state")).toHaveTextContent("In progress"),
  );
});

it("names who a handed-off task went to, not its raw labels, and never says Stuck", async () => {
  server.ticket = {
    ...server.ticket,
    ask: null,
    labels: [
      ...server.ticket.labels,
      { key: "omni-task", value: "" },
      { key: "omni-via", value: "Builder" },
      { key: "waiting", value: "on Builder, which does it" },
      { key: "omni-via-thread", value: "conv_thread" },
      { key: "omni-via-chat", value: "conv_chat" },
    ],
  };
  server.started = false;
  server.stuck = true;
  server.handOff = {
    agent: "Builder",
    session_id: "conv_thread",
    started: false,
    since: 0,
    stalled: true,
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-handed-to")).toHaveTextContent(
      "Builder · not started yet",
    ),
  );
  expect(screen.getByTestId("factory-ticket-task-state")).toHaveTextContent("To do");
  const panel = screen.getByTestId("factory-ticket-panel");
  for (const raw of ["omni-via", "conv_thread", "conv_chat", "which does it"])
    expect(panel).not.toHaveTextContent(raw);
});

it("names the task the receiving agent filed it as, once it acknowledged", async () => {
  server.ticket = {
    ...server.ticket,
    ask: null,
    labels: [...server.ticket.labels, { key: "omni-via", value: "Builder" }],
  };
  server.handOff = {
    agent: "Builder",
    session_id: "conv_thread",
    started: true,
    acknowledged: true,
    their_task: "T-3",
    since: 0,
    stalled: false,
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-handed-to")).toHaveTextContent(
      "Builder · filed as its T-3",
    ),
  );
  expect(screen.getByTestId("factory-ticket-task-state")).toHaveTextContent("In progress");
});

it("names only the agent when its acknowledgement names no task of its own", async () => {
  server.ticket = {
    ...server.ticket,
    ask: null,
    labels: [...server.ticket.labels, { key: "omni-via", value: "Builder" }],
  };
  server.handOff = {
    agent: "Builder",
    session_id: "conv_thread",
    started: true,
    acknowledged: true,
    their_task: null,
    since: 0,
    stalled: false,
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-handed-to")).toHaveTextContent(/^Builder$/),
  );
  expect(screen.getByTestId("factory-ticket-panel")).not.toHaveTextContent("acknowledged");
});

it("still shows what a handed-off task waits on once that's more than the hand-off", async () => {
  server.ticket = {
    ...server.ticket,
    ask: null,
    labels: [
      ...server.ticket.labels,
      { key: "omni-via", value: "Builder" },
      { key: "waiting", value: "on Dana's approval of the schema" },
    ],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await waitFor(() => expect(screen.getByTestId("factory-ticket-handed-to")).toBeInTheDocument());
  expect(screen.getByTestId("factory-ticket-panel")).toHaveTextContent(
    "on Dana's approval of the schema",
  );
});

it("shows a deploy wait once, by its pull request, with no waiting chip", async () => {
  server.ticket = {
    ...server.ticket,
    ask: null,
    labels: [
      ...server.ticket.labels,
      { key: "waiting", value: "on a deployed check of acme/app@3569deef5d23 (#817)" },
    ],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const wait = await screen.findByTestId("factory-ticket-recorded-wait");
  expect(wait).toHaveTextContent("Waiting for the deploy that includes #817");
  const panel = screen.getByTestId("factory-ticket-panel");
  expect(panel).not.toHaveTextContent("waiting:");
  expect(panel).not.toHaveTextContent("3569deef5d23");
});

it("shows a recorded wait once, in plain words, with no bookkeeping chip", async () => {
  server.ticket = {
    ...server.ticket,
    ask: null,
    labels: [
      ...server.ticket.labels,
      { key: "category", value: "Reviews" },
      { key: "waiting", value: "on T-12" },
      { key: "cancelled-with", value: "T-3" },
    ],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  await within(panel).findByText("category: Reviews");
  expect(within(panel).getAllByTestId("factory-ticket-recorded-wait")).toHaveLength(1);
  expect(within(panel).getByTestId("factory-ticket-recorded-wait")).toHaveTextContent(
    /^Waiting on T-12$/,
  );
  expect(panel).not.toHaveTextContent("waiting:");
  expect(panel).not.toHaveTextContent("cancelled-with");
});

it("adds no wait line when its open question already says Waiting on you", async () => {
  server.ticket = {
    ...server.ticket,
    labels: [...server.ticket.labels, { key: "waiting", value: "on T-12" }],
  };
  server.needsYou = true;
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-task-state")).toHaveTextContent("Waiting on you"),
  );
  const panel = screen.getByTestId("factory-ticket-panel");
  expect(within(panel).queryByTestId("factory-ticket-recorded-wait")).toBeNull();
  expect(panel).not.toHaveTextContent("waiting:");
  expect(panel).not.toHaveTextContent("on T-12");
});

it("words a deploy wait's Activity entry as the wait line does", async () => {
  const held = { key: "waiting", value: "on a deployed check of acme/app@4f1c2d9e8a7b (#57)" };
  server.ticket = {
    ...server.ticket,
    ask: null,
    labels: [...server.ticket.labels, held],
    last_position: 2,
  };
  server.events = [
    {
      id: "event-1",
      position: 1,
      kind: "created",
      user_id: null,
      session_id: "conv_builder",
      payload: { labels: ticket().labels },
      created_at: FILED_AT,
    },
    {
      id: "event-2",
      position: 2,
      kind: "updated",
      user_id: null,
      session_id: "conv_builder",
      payload: { changes: { labels: [...ticket().labels, held] } },
      created_at: FILED_AT + 60,
    },
  ];
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  const entry = await within(panel).findByText(/is waiting for the deploy that includes #57/);
  expect(entry.closest("[data-testid=factory-ticket-event]")).not.toHaveTextContent("set waiting");
  expect(within(panel).getByTestId("factory-ticket-recorded-wait")).toHaveTextContent(
    /^Waiting for the deploy that includes #57$/,
  );
  expect(panel).not.toHaveTextContent("4f1c2d9e8a7b");
  expect(panel).not.toHaveTextContent("waiting:");
});

it("says Waiting on you when its row does, for a question asked on a sub-task", async () => {
  server.ticket = { ...server.ticket, ask: null };
  server.needsYou = true;
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-task-state")).toHaveTextContent("Waiting on you"),
  );
});

it("has one header with the way back, no breadcrumb, and no bare + for labels", async () => {
  server.ticket = { ...server.ticket, ask: null };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  await within(panel).findByTestId("factory-ticket-agent-assignee");
  const header = panel.querySelector("header") as HTMLElement;
  expect(within(header).getByTestId("factory-ticket-back")).toHaveTextContent("Tasks");
  // The title and number follow just below, so the header doesn't repeat them.
  expect(header).not.toHaveTextContent("Ship the payments retry");
  expect(header).not.toHaveTextContent("T-17");
  expect(within(panel).queryAllByText("T-17").length).toBeLessThanOrEqual(1);
  expect(within(panel).queryByRole("button", { name: "Add or remove labels" })).toBeNull();
});

it("on a phone's Tasks sheet, the way back takes the sheet's own header", async () => {
  setDesktopLayout(false);
  server.ticket = { ...server.ticket, ask: null };
  const onBack = vi.fn();
  mount(
    <MobilePanelDrawer open title="Tasks" onClose={() => undefined} testId="drawer">
      <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={onBack} />
    </MobilePanelDrawer>,
  );
  const drawer = await screen.findByTestId("drawer");
  await within(drawer).findByTestId("factory-ticket-agent-assignee");
  const [sheetHeader, ...rest] = Array.from(drawer.querySelectorAll("header")).filter(
    (header) => !header.hidden,
  );
  expect(rest).toHaveLength(0);
  expect(within(sheetHeader).getByTestId("factory-ticket-back")).toHaveTextContent("Tasks");
  // The back row stands in for the sheet's "Tasks" title, and the link button sits beside ×.
  // (The sheet's CSS hides its heading when a title marker sits beside it.)
  const back = within(sheetHeader).getByTestId("factory-ticket-back");
  const marker = back.closest("[data-mobile-panel-title]") as HTMLElement;
  expect(marker.parentElement).toContainElement(
    within(sheetHeader).getByRole("heading", { name: "Tasks" }),
  );
  expect(within(sheetHeader).getByRole("button", { name: "Close" })).toBeTruthy();
  // The link button comes along beside ×, still a 44px target.
  const link = within(sheetHeader).getByRole("button", { name: /link/i });
  expect(link.parentElement).toHaveClass("[&>button]:size-11");
  await userEvent.click(within(sheetHeader).getByTestId("factory-ticket-back"));
  expect(onBack).toHaveBeenCalledOnce();
});

it("on a phone, makes every control a tap target and lets sub-task titles wrap", async () => {
  setDesktopLayout(false);
  server.ticket = { ...server.ticket, ask: null };
  server.subtasks = {
    task_id: TICKET_ID,
    progress: { done: 0, total: 1, state: "in_progress" },
    data: [subtask("m1", "Move the nightly export onto the new scheduler")],
  };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const panel = await screen.findByTestId("factory-ticket-panel");
  // The panel's controls take the 44px phone rule (see .factory-ticket-touch in index.css).
  expect(panel).toHaveClass("factory-ticket-touch");
  expect(within(panel).getByTestId("factory-ticket-back")).toHaveClass("mobile-touch-target");
  const row = await screen.findByTestId("task-subtask-m1");
  const title = within(row).getByRole("button", {
    name: /^(T-\d+ )?Move the nightly export onto the new scheduler$/,
  });
  // On a phone the whole title shows on a line of its own; only desktop cuts it to one line.
  expect(title).toHaveClass("break-words", "md:truncate");
  expect(title.nextElementSibling).toHaveClass("max-md:basis-full");
  expect(title).not.toHaveClass("truncate");
  expect(title.className).not.toMatch(/line-clamp/);
});

it("offers only the person's moves in the State select: finish as Done or Canceled, then Reopen", async () => {
  server.permissionLevel = LEVEL_EDIT;
  server.ticket = { ...server.ticket, ask: null, requested_by: VIEWER };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  const state = await screen.findByRole("combobox", { name: "State" });
  expect(state).toHaveTextContent("In progress");
  await userEvent.click(state);
  const listbox = await screen.findByRole("listbox");
  expect(within(listbox).getByText("Finish as")).toBeVisible();
  expect(
    within(listbox)
      .getAllByRole("option")
      .map((option) => option.textContent),
  ).toEqual(["Done", "Canceled"]);
  // The board's stages are the agent's own workflow.
  expect(listbox).not.toHaveTextContent(/Build|Shipped|Won't do/);
  await userEvent.click(within(listbox).getByRole("option", { name: "Done" }));
  await waitFor(() => expect(server.stageWrites).toEqual([{ stage_id: "shipped" }]));
  await waitFor(() =>
    expect(screen.getByRole("combobox", { name: "State" })).toHaveTextContent("Done"),
  );
  await userEvent.click(screen.getByRole("combobox", { name: "State" }));
  const finished = await screen.findByRole("listbox");
  expect(
    within(finished)
      .getAllByRole("option")
      .map((option) => option.textContent),
  ).toEqual(["Reopen"]);
  await userEvent.click(within(finished).getByRole("option", { name: "Reopen" }));
  await waitFor(() =>
    expect(server.stageWrites).toEqual([{ stage_id: "shipped" }, { stage_id: "in_progress" }]),
  );
});

it("cancels from the State select through the same confirm as its header, telling the workers to stop", async () => {
  server.permissionLevel = LEVEL_EDIT;
  server.ticket = { ...server.ticket, ask: null, requested_by: VIEWER };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await userEvent.click(await screen.findByRole("combobox", { name: "State" }));
  await userEvent.click(await screen.findByRole("option", { name: "Canceled" }));
  // Choosing Canceled asks first, as the header's Cancel does, and writes nothing yet.
  const dialog = await screen.findByRole("dialog", { name: "Cancel this task?" });
  expect(server.stageWrites).toEqual([]);
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel task" }));
  await waitFor(() =>
    expect(server.stageWrites).toEqual([
      { stage_id: "dropped", comment: "Canceled by its requester." },
    ]),
  );
  await waitFor(() =>
    expect(screen.getByRole("combobox", { name: "State" })).toHaveTextContent("Canceled"),
  );
});

it("offers Canceled in the State select only to the task's requester", async () => {
  server.permissionLevel = LEVEL_EDIT;
  server.ticket = { ...server.ticket, ask: null };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await userEvent.click(await screen.findByRole("combobox", { name: "State" }));
  const listbox = await screen.findByRole("listbox");
  expect(
    within(listbox)
      .getAllByRole("option")
      .map((option) => option.textContent),
  ).toEqual(["Done"]);
});

it("shows a read-only viewer the task's state as plain text", async () => {
  server.permissionLevel = LEVEL_READ;
  server.ticket = { ...server.ticket, ask: null };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByTestId("factory-ticket-task-state")).toHaveTextContent("In progress");
  expect(screen.queryByRole("combobox", { name: "State" })).toBeNull();
});

it("lets the task's requester cancel it from its header, finishing it as Canceled", async () => {
  server.permissionLevel = LEVEL_EDIT;
  server.ticket = { ...server.ticket, ask: null, requested_by: VIEWER };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await userEvent.click(await screen.findByRole("button", { name: "Cancel task" }));
  // Keeping it closes the question and leaves the task alone.
  await userEvent.click(await screen.findByRole("button", { name: "Keep it" }));
  expect(server.stageWrites).toEqual([]);
  await userEvent.click(screen.getByRole("button", { name: "Cancel task" }));
  await userEvent.type(
    await screen.findByRole("textbox", { name: "Why cancel it? (optional)" }),
    "No longer needed",
  );
  const dialog = screen.getByRole("dialog", { name: "Cancel this task?" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel task" }));
  await waitFor(() =>
    expect(server.stageWrites).toEqual([
      { stage_id: "dropped", comment: "Canceled by its requester: No longer needed" },
    ]),
  );
  await waitFor(() =>
    expect(screen.getByTestId("factory-ticket-task-state")).toHaveTextContent("Canceled"),
  );
  // A finished task has nothing left to cancel.
  expect(screen.queryByRole("button", { name: "Cancel task" })).toBeNull();
});

it("offers Cancel only on a task the viewer filed and may change", async () => {
  server.permissionLevel = LEVEL_EDIT;
  server.ticket = { ...server.ticket, ask: null };
  const { unmount } = mount(
    <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />,
  );
  // Someone else filed this one.
  expect(await screen.findByTestId("factory-ticket-panel")).toBeInTheDocument();
  expect(await screen.findByRole("button", { name: "Copy link to ticket" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Cancel task" })).toBeNull();
  unmount();
  server.permissionLevel = LEVEL_READ;
  server.ticket = { ...server.ticket, requested_by: VIEWER };
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByRole("button", { name: "Copy link to ticket" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Cancel task" })).toBeNull();
});

it("keeps the cancel question open with the server's reason when canceling fails", async () => {
  server.permissionLevel = LEVEL_EDIT;
  server.ticket = { ...server.ticket, ask: null, requested_by: VIEWER };
  server.stageRefusal = "This board no longer lets you move tickets.";
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  await userEvent.click(await screen.findByRole("button", { name: "Cancel task" }));
  const dialog = await screen.findByRole("dialog", { name: "Cancel this task?" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel task" }));
  expect(await within(dialog).findByRole("alert")).toHaveTextContent(
    "This board no longer lets you move tickets.",
  );
  expect(server.stageWrites).toEqual([
    { stage_id: "dropped", comment: "Canceled by its requester." },
  ]);
  expect(screen.getByTestId("factory-ticket-task-state")).not.toHaveTextContent("Canceled");
});

function Path() {
  return <output aria-label="Path">{useLocation().pathname}</output>;
}

it("starts the task's chat from its detail, and the button then opens that same chat", async () => {
  mount(
    <>
      <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />
      <Path />
    </>,
  );
  await userEvent.click(await screen.findByRole("button", { name: "Chat about this task" }));
  await waitFor(() => expect(screen.getByLabelText("Path")).toHaveTextContent("/c/conv_task"));
  expect(server.taskChatOpens).toBe(1);
  // The chat exists now, so the same control opens it, not a new one.
  await userEvent.click(await screen.findByRole("button", { name: "Open task chat" }));
  await waitFor(() => expect(server.taskChatOpens).toBe(2));
  expect(screen.getByLabelText("Path")).toHaveTextContent("/c/conv_task");
});

it("offers no task chat when the task's chat can't be read, instead of failing on each press", async () => {
  server.taskChatReadStatus = 404;
  mount(<TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />);
  expect(await screen.findByTestId("factory-ticket-panel")).toBeInTheDocument();
  await waitFor(() => expect(server.taskChatOpens).toBe(0));
  expect(screen.queryByTestId("task-detail-chat")).toBeNull();
  expect(screen.queryByRole("button", { name: "Chat about this task" })).toBeNull();
});

it("opens the task's chat from inside it without going anywhere new", async () => {
  server.taskChat = "conv_task";
  mount(
    <>
      <TaskDetail projectId={PROJECT_ID} ticketId={TICKET_ID} onBack={() => undefined} />
      <Path />
    </>,
    "/c/conv_task",
  );
  await userEvent.click(await screen.findByRole("button", { name: "Open task chat" }));
  await waitFor(() => expect(server.taskChatOpens).toBe(1));
  expect(screen.getByLabelText("Path")).toHaveTextContent("/c/conv_task");
});
