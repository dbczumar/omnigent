import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { globalTaskKeys, type GlobalTask } from "@/lib/globalTasksApi";
import type { ScheduledTask, ScheduledTaskRun } from "@/lib/scheduledTasksApi";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { resetOpenedTasksForTesting, markTaskOpened } from "@/store/taskOpened";
import { useFiledAutomations } from "@/projectHome/FactoryProjectAutomations";
import type * as AutomationsModule from "@/projectHome/FactoryProjectAutomations";
import { SCHEDULED_TASKS_KEY } from "@/hooks/useScheduledTasks";
import { useAgentTasks } from "@/shell/agentTasks/AgentTasksPanel";
import { useBoardAgent } from "@/shell/agentTasks/useBoardAgent";
import { listScheduledTaskRuns, listScheduledTasks } from "@/lib/scheduledTasksApi";
import { getSession, stopSession } from "@/lib/sessionsApi";
import { useIsMobileViewport } from "@/hooks/useIsMobileViewport";
import { toast } from "sonner";
import { AgentActivityTray } from "./AgentActivityTray";

vi.mock("@/shell/agentTasks/AgentTasksPanel", () => ({ useAgentTasks: vi.fn() }));
vi.mock("@/shell/agentTasks/useBoardAgent", () => ({ useBoardAgent: vi.fn() }));
vi.mock("@/projectHome/FactoryProjectAutomations", () => ({ useFiledAutomations: vi.fn() }));
vi.mock("@/lib/scheduledTasksApi", async () => ({
  ...(await vi.importActual<Record<string, unknown>>("@/lib/scheduledTasksApi")),
  listScheduledTaskRuns: vi.fn(),
  listScheduledTasks: vi.fn(),
}));
vi.mock("@/lib/sessionsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getSession: vi.fn(),
  stopSession: vi.fn(),
}));
vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));
vi.mock("@/pages/globalTasks/openGlobalTask", () => ({ openGlobalTask: vi.fn() }));
const navigate = vi.fn();
vi.mock("@/lib/routing", () => ({ useNavigate: () => navigate }));
vi.mock("@/hooks/useIsMobileViewport", async () => ({
  ...(await vi.importActual<Record<string, unknown>>("@/hooks/useIsMobileViewport")),
  useIsMobileViewport: vi.fn(() => false),
}));

const BOARD = "agent-board";
const OTHER_BOARD = "other-board";
const NOW_S = Math.floor(Date.now() / 1000);

const GMAIL_PROMPT =
  "This automation watches Gmail and starts one Omnigent session for each new email.";

function task(overrides: Partial<GlobalTask> & { id: string; title: string }): GlobalTask {
  return {
    number: null,
    project_id: BOARD,
    project_name: "Agent",
    latest_update: "",
    stage: { id: "s", name: "In progress", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: null,
    owner_id: null,
    agent: null,
    target_date: null,
    created_at: NOW_S,
    updated_at: NOW_S,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    ...overrides,
  } as GlobalTask;
}

function automation(overrides: Partial<ScheduledTask> & { id: string }): ScheduledTask {
  return {
    name: "Gmail emails",
    prompt: GMAIL_PROMPT,
    sessionMode: "continue",
    omniAgentId: BOARD,
    lastCheckedAt: NOW_S - 240,
    checking: false,
    ...overrides,
  } as ScheduledTask;
}

/** A scheduled automation with no event source, as the server lists it on its agent's board. */
function scheduled(overrides: Partial<ScheduledTask> & { id: string }): ScheduledTask {
  return {
    name: "Every 15 minutes",
    prompt: "Post the status summary.",
    sessionMode: "new",
    rrule: "FREQ=MINUTELY;INTERVAL=15",
    omniAgentId: BOARD,
    projectId: BOARD,
    lastCheckedAt: null,
    lastRunAt: null,
    lastRunStatus: "succeeded",
    checking: false,
    nextRunAt: "2026-12-31T17:00:00Z",
    ...overrides,
  } as ScheduledTask;
}

function run(ticket: {
  id: string;
  added: boolean;
  projectId?: string;
  /** Seconds before now the run was scheduled; a minute by default. */
  agoS?: number;
}): ScheduledTaskRun {
  return {
    scheduledAt: NOW_S - (ticket.agoS ?? 60),
    agentTicket: {
      id: ticket.id,
      number: 1,
      title: "Filed",
      added: ticket.added,
      projectId: ticket.projectId ?? BOARD,
    },
  } as unknown as ScheduledTaskRun;
}

/** The agent's task list; a refetch reads *fresh*, the same rows unless given. */
function mockAgentTasks(rows: GlobalTask[], fresh: GlobalTask[] | Error = rows) {
  const refetch = vi.fn(async () =>
    fresh instanceof Error
      ? { isError: true, error: fresh, data: { data: rows } }
      : { isError: false, data: { data: fresh } },
  );
  vi.mocked(useAgentTasks).mockReturnValue({ data: { data: rows }, refetch } as never);
}

function mockAutomations(tasks: ScheduledTask[]) {
  vi.mocked(useFiledAutomations).mockReturnValue({ tasks } as never);
}

function renderTray(conversationId: string | null = null) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const result = render(
    <QueryClientProvider client={client}>
      <AgentActivityTray boardId={BOARD} conversationId={conversationId} />
    </QueryClientProvider>,
  );
  return { ...result, client };
}

/** A worker session as the server labels it for the task it works. */
function worker(
  id: string,
  ticketId: string,
  status: "running" | "idle" = "running",
  extra: { backgroundWorkRunning?: boolean; createdAt?: number } = {},
) {
  return {
    id,
    status,
    createdAt: NOW_S - 12 * 60,
    labels: { "omnigent.factory_ticket_worker": ticketId },
    ...extra,
  } as never;
}

/** Natural widths of the chips the tray measures, by kind. */
const SIZER_WIDTHS: Record<string, number> = { task: 120, source: 80, watching: 90, more: 70 };

/**
 * Lays the tray out `rowWidth` wide, with every chip copy at its kind's width, as a browser
 * would. jsdom has no layout, and the tray fits its chips to measured widths.
 */
function layOutTray(rowWidth: number) {
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (
    this: HTMLElement,
  ) {
    const kind = this.dataset.traySize;
    const width =
      this.dataset.testid === "agent-activity-tray"
        ? rowWidth
        : kind
          ? (SIZER_WIDTHS[kind] ?? 0)
          : 0;
    return { width, height: 0, top: 0, left: 0, right: width, bottom: 0, x: 0, y: 0 } as DOMRect;
  });
}

async function hoverChip(name: string) {
  const trigger = screen.getByRole("button", { name });
  fireEvent.pointerEnter(trigger, { pointerType: "mouse" });
  fireEvent.focus(trigger);
  return trigger;
}

beforeEach(() => {
  vi.mocked(useBoardAgent).mockReturnValue({ id: "a", project_id: BOARD, builtin: null } as never);
  mockAgentTasks([]);
  mockAutomations([]);
  vi.mocked(listScheduledTaskRuns).mockResolvedValue([]);
  vi.mocked(getSession).mockResolvedValue({
    id: "w1",
    status: "running",
    createdAt: NOW_S - 12 * 60,
  } as never);
  vi.mocked(stopSession).mockResolvedValue({} as never);
  resetOpenedTasksForTesting();
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.clearAllMocks();
  vi.mocked(useIsMobileViewport).mockReturnValue(false);
});

describe("AgentActivityTray", () => {
  it("renders nothing when nothing is running and nothing is watched", () => {
    renderTray();
    expect(screen.queryByTestId("agent-activity-tray")).toBeNull();
  });

  it("does not show a done task or a task that does not spin", () => {
    mockAgentTasks([
      task({ id: "d", title: "Finished", state: "done", running: true, spinning: true }),
      task({ id: "q", title: "Queued" }),
    ]);
    renderTray();
    expect(screen.queryByTestId("agent-activity-tray")).toBeNull();
  });

  it("shows one chip per running task, with the spinner and a truncating title", () => {
    mockAgentTasks([
      task({
        id: "r1",
        title: "Find why the stall happens",
        running: true,
        spinning: true,
        step: "Reading logs",
      }),
      task({ id: "r2", title: "Drop the card", running: true, spinning: true }),
    ]);
    renderTray();
    const tray = screen.getByTestId("agent-activity-tray");
    expect(tray.className).toContain("flex-nowrap");
    const first = screen.getByRole("button", { name: "Find why the stall happens" });
    expect(within(first).getByTestId("running-dot")).toBeInTheDocument();
    expect(within(first).getByText("Find why the stall happens")).toHaveClass("truncate");
    expect(screen.getByRole("button", { name: "Drop the card" })).toBeInTheDocument();
  });

  it("opens a HoverCard with the step, start time, sub-tasks and actions", async () => {
    mockAgentTasks([
      task({
        id: "r1",
        title: "Find why the stall happens",
        running: true,
        spinning: true,
        step: "Reading the coordinator logs",
        worker_session_ids: ["w1"],
        sub_tasks: [
          task({ id: "s1", title: "Reproduce the stall", state: "done" }),
          task({ id: "s2", title: "Find the drop point", running: true, spinning: true }),
          task({ id: "s3", title: "Add a regression test" }),
        ],
      }),
    ]);
    renderTray();
    await hoverChip("Find why the stall happens");
    expect(await screen.findByText("Reading the coordinator logs")).toBeInTheDocument();
    expect(await screen.findByText("Started 12 min ago")).toBeInTheDocument();
    const subtasks = screen.getByRole("list", { name: "Sub-tasks" });
    const states = within(subtasks)
      .getAllByTestId("agent-activity-subtask")
      .map((item) => item.getAttribute("data-state"));
    expect(states).toEqual(["done", "running", "not-started"]);
    expect(screen.getByText("Reproduce the stall")).toHaveClass("line-through");
    expect(screen.getByRole("button", { name: "Open task" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
  });

  it("Open task opens the task the way the Tasks page row does", async () => {
    const row = task({
      id: "r1",
      title: "Find why the stall happens",
      running: true,
      spinning: true,
    });
    mockAgentTasks([row]);
    renderTray();
    await hoverChip("Find why the stall happens");
    fireEvent.click(await screen.findByRole("button", { name: "Open task" }));
    expect(openGlobalTask).toHaveBeenCalledWith(row, expect.any(Function), null);
  });

  it("Stop asks only this task's running workers to stop", async () => {
    mockAgentTasks([
      task({
        id: "r1",
        title: "Find why the stall happens",
        running: true,
        spinning: true,
        worker_session_ids: ["w1", "w2", "w3"],
      }),
    ]);
    // w2 is idle; w3 runs but is a linked chat, labeled as another task's worker.
    vi.mocked(getSession).mockImplementation(async (id: string) => {
      if (id === "w1") return worker("w1", "r1");
      if (id === "w2") return worker("w2", "r1", "idle");
      return worker("w3", "other-task");
    });
    renderTray();
    await hoverChip("Find why the stall happens");
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopSession).toHaveBeenCalledWith("w1"));
    expect(stopSession).toHaveBeenCalledTimes(1);
  });

  it("Stop never stops the chat it is opened from", async () => {
    mockAgentTasks([
      task({
        id: "r1",
        title: "Find why the stall happens",
        running: true,
        spinning: true,
        worker_session_ids: ["current", "w1"],
      }),
    ]);
    vi.mocked(getSession).mockImplementation(async (id: string) => worker(id, "r1"));
    renderTray("current");
    await hoverChip("Find why the stall happens");
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopSession).toHaveBeenCalledWith("w1"));
    expect(stopSession).not.toHaveBeenCalledWith("current");
  });

  it("Stop also stops a running sub-task's workers and refreshes the task list", async () => {
    mockAgentTasks([
      task({
        id: "parent",
        title: "Ship the export",
        spinning: true,
        sub_tasks: [
          task({
            id: "sub",
            title: "Write the export code",
            running: true,
            spinning: true,
            worker_session_ids: ["sw1"],
          }),
        ],
      }),
    ]);
    vi.mocked(getSession).mockImplementation(async (id: string) => worker(id, "sub"));
    const { client } = renderTray();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await hoverChip("Ship the export");
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopSession).toHaveBeenCalledWith("sw1"));
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: globalTaskKeys.all }));
  });

  it("shows when a sub-task's work started while its worker's turn is idle", async () => {
    // The worker runs a long shell in the background: the list reports the sub-task running,
    // while the session's status is idle.
    mockAgentTasks([
      task({
        id: "parent",
        title: "Ship the export",
        spinning: true,
        worker_session_ids: ["pw"],
        sub_tasks: [
          task({
            id: "sub",
            title: "Write the export code",
            running: true,
            spinning: true,
            worker_session_ids: ["sw1"],
          }),
        ],
      }),
    ]);
    vi.mocked(getSession).mockImplementation(async (id: string) =>
      id === "pw"
        ? worker("pw", "parent", "idle", { createdAt: NOW_S - 3 * 3600 })
        : worker("sw1", "sub", "idle", { backgroundWorkRunning: true }),
    );
    renderTray();
    await hoverChip("Ship the export");
    expect(await screen.findByText("Started 12 min ago")).toBeInTheDocument();
  });

  it("Stop stops a running sub-task's worker whose turn is idle while its background work runs", async () => {
    mockAgentTasks([
      task({
        id: "parent",
        title: "Ship the export",
        spinning: true,
        worker_session_ids: ["pw", "current"],
        sub_tasks: [
          task({
            id: "sub",
            title: "Write the export code",
            running: true,
            spinning: true,
            worker_session_ids: ["sw1", "sw2", "chat"],
          }),
        ],
      }),
    ]);
    // sw1 runs a shell in the background; sw2 is idle with nothing running; chat works but is
    // not labelled as the sub-task's worker; pw is the parent's idle coordinator; current is the
    // chat the tray sits in.
    vi.mocked(getSession).mockImplementation(async (id: string) => {
      if (id === "sw1") return worker("sw1", "sub", "idle", { backgroundWorkRunning: true });
      if (id === "sw2") return worker("sw2", "sub", "idle");
      if (id === "chat")
        return worker("chat", "other-task", "idle", { backgroundWorkRunning: true });
      if (id === "current") return worker("current", "parent", "running");
      return worker("pw", "parent", "idle");
    });
    renderTray("current");
    await hoverChip("Ship the export");
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopSession).toHaveBeenCalledWith("sw1"));
    expect(stopSession).toHaveBeenCalledTimes(1);
    expect(toast.error).not.toHaveBeenCalled();
  });

  it("Stop stops a running sub-task's idle-status workers when none reads as working", async () => {
    mockAgentTasks([
      task({
        id: "parent",
        title: "Ship the export",
        spinning: true,
        sub_tasks: [
          task({
            id: "sub",
            title: "Write the export code",
            running: true,
            spinning: true,
            worker_session_ids: ["sw1", "chat"],
          }),
        ],
      }),
    ]);
    vi.mocked(getSession).mockImplementation(async (id: string) =>
      id === "sw1" ? worker("sw1", "sub", "idle") : worker("chat", "other-task", "idle"),
    );
    renderTray();
    await hoverChip("Ship the export");
    expect(await screen.findByText("Started 12 min ago")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopSession).toHaveBeenCalledWith("sw1"));
    expect(stopSession).toHaveBeenCalledTimes(1);
  });

  it("Stop re-reads the list and leaves an idle worker of a task that has since stopped", async () => {
    const sub = task({
      id: "sub",
      title: "Write the export code",
      running: true,
      spinning: true,
      worker_session_ids: ["sw1"],
    });
    const parent = task({
      id: "parent",
      title: "Ship the export",
      spinning: true,
      sub_tasks: [sub],
    });
    // Read now, the sub-task isn't running any more; its worker reads idle either way.
    const stopped = {
      ...parent,
      spinning: false,
      sub_tasks: [{ ...sub, running: false, spinning: false }],
    };
    mockAgentTasks([parent], [stopped]);
    vi.mocked(getSession).mockImplementation(async () => worker("sw1", "sub", "idle"));
    renderTray();
    await hoverChip("Ship the export");
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        "Nothing to stop: this task's work isn't running in a worker.",
      ),
    );
    expect(stopSession).not.toHaveBeenCalled();
  });

  it("Stop takes no idle worker when the list can't be re-read, but stops working ones", async () => {
    const rows = [
      task({
        id: "parent",
        title: "Ship the export",
        spinning: true,
        sub_tasks: [
          task({
            id: "sub",
            title: "Write the export code",
            running: true,
            spinning: true,
            worker_session_ids: ["idle", "bg"],
          }),
        ],
      }),
    ];
    mockAgentTasks(rows, new Error("offline"));
    vi.mocked(getSession).mockImplementation(async (id: string) =>
      id === "bg"
        ? worker("bg", "sub", "idle", { backgroundWorkRunning: true })
        : worker("idle", "sub", "idle"),
    );
    renderTray();
    await hoverChip("Ship the export");
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopSession).toHaveBeenCalledWith("bg"));
    expect(stopSession).toHaveBeenCalledTimes(1);
  });

  it("does not bring back an earlier start when the read on open fails", async () => {
    mockAgentTasks([
      task({
        id: "r1",
        title: "Find why the stall happens",
        running: true,
        spinning: true,
        worker_session_ids: ["w1"],
      }),
    ]);
    vi.mocked(getSession).mockRejectedValue(new Error("offline"));
    const { client } = renderTray();
    client.setQueryData(
      ["agent-activity-session", "w1"],
      worker("w1", "r1", "running", { createdAt: NOW_S - 3 * 3600 }),
    );
    await hoverChip("Find why the stall happens");
    expect(await screen.findByRole("button", { name: "Stop" })).toBeInTheDocument();
    await waitFor(() => expect(getSession).toHaveBeenCalled());
    await act(async () => {
      await new Promise((resolve) => {
        setTimeout(resolve, 50);
      });
    });
    expect(screen.queryByText(/^Started /)).not.toBeInTheDocument();
  });

  it("says so when Stop finds no worker doing the task's running work", async () => {
    mockAgentTasks([
      task({
        id: "r1",
        title: "Find why the stall happens",
        running: true,
        spinning: true,
        worker_session_ids: ["chat"],
      }),
    ]);
    // The task runs through a linked chat that isn't its worker, so there is no worker to stop.
    vi.mocked(getSession).mockImplementation(async () => worker("chat", "other-task"));
    renderTray();
    await hoverChip("Find why the stall happens");
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        "Nothing to stop: this task's work isn't running in a worker.",
      ),
    );
    expect(stopSession).not.toHaveBeenCalled();
  });

  it("reads the start anew when the card opens rather than from an earlier read", async () => {
    mockAgentTasks([
      task({
        id: "r1",
        title: "Find why the stall happens",
        running: true,
        spinning: true,
        worker_session_ids: ["w1"],
      }),
    ]);
    let release: () => void = () => {};
    const fresh = new Promise<void>((resolve) => {
      release = resolve;
    });
    vi.mocked(getSession).mockImplementation(async (id: string) => {
      await fresh;
      return worker(id, "r1");
    });
    const { client } = renderTray();
    client.setQueryData(
      ["agent-activity-session", "w1"],
      worker("w1", "r1", "running", { createdAt: NOW_S - 3 * 3600 }),
    );
    await hoverChip("Find why the stall happens");
    expect(await screen.findByRole("button", { name: "Stop" })).toBeInTheDocument();
    expect(screen.queryByText(/^Started /)).not.toBeInTheDocument();
    act(() => release());
    expect(await screen.findByText("Started 12 min ago")).toBeInTheDocument();
    expect(screen.queryByText("Started 3 h ago")).not.toBeInTheDocument();
  });

  it("shows a parent with a running sub-task as running", () => {
    mockAgentTasks([
      task({
        id: "parent",
        title: "Ship the export",
        spinning: true,
        sub_tasks: [
          task({ id: "sub", title: "Write the export code", running: true, spinning: true }),
        ],
      }),
    ]);
    renderTray();
    expect(screen.getByRole("button", { name: "Ship the export" })).toBeInTheDocument();
    expect(
      within(screen.getByRole("button", { name: "Ship the export" })).getByTestId("running-dot"),
    ).toBeInTheDocument();
  });

  it("opens a task from the chat it sits in, as the Tasks panel does", async () => {
    const row = task({
      id: "r1",
      title: "Find why the stall happens",
      running: true,
      spinning: true,
    });
    mockAgentTasks([row]);
    renderTray("chat-1");
    fireEvent.click(screen.getByRole("button", { name: "Find why the stall happens" }));
    expect(openGlobalTask).toHaveBeenCalledWith(row, expect.any(Function), "chat-1");
  });

  it("shows every chip while the row has not been laid out", () => {
    mockAgentTasks(
      [1, 2, 3, 4, 5].map((n) =>
        task({ id: `r${n}`, title: `Running ${n}`, running: true, spinning: true }),
      ),
    );
    mockAutomations([automation({ id: "g1", name: "Gmail emails" })]);
    renderTray();
    const tray = screen.getByTestId("agent-activity-tray");
    // Five task chips and the source chip, which opens its automation.
    expect(within(tray).getAllByRole("button")).toHaveLength(6);
    expect(within(tray).getByTestId("agent-activity-watch")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-activity-more")).toBeNull();
  });

  describe("when the chips don't all fit", () => {
    const user = () => userEvent.setup();

    it("leaves the row as it is when everything fits", () => {
      layOutTray(1000);
      mockAgentTasks([task({ id: "r1", title: "Running 1", running: true, spinning: true })]);
      mockAutomations([automation({ id: "g1" }), automation({ id: "g2", name: "More mail" })]);
      renderTray();
      expect(screen.getAllByTestId("agent-activity-watch")).toHaveLength(2);
      expect(screen.queryByTestId("agent-activity-watching")).toBeNull();
      expect(screen.queryByTestId("agent-activity-more")).toBeNull();
    });

    it("merges the sources first, then puts the tasks that don't fit into +N more", () => {
      mockAgentTasks(
        [1, 2, 3].map((n) =>
          task({ id: `r${n}`, title: `Running ${n}`, running: true, spinning: true }),
        ),
      );
      mockAutomations([
        automation({ id: "g1" }),
        automation({ id: "g2", name: "More mail" }),
        automation({ id: "g3", name: "Even more mail" }),
      ]);
      // Three tasks beside "Watching 3": 3 × 120 + 90 = 450, but not beside three sources.
      layOutTray(450);
      const { unmount } = renderTray();
      expect(screen.getByRole("button", { name: "Watching 3 sources" })).toBeInTheDocument();
      expect(screen.queryByTestId("agent-activity-watch")).toBeNull();
      expect(screen.getAllByRole("button", { name: /^Running / })).toHaveLength(3);
      expect(screen.queryByTestId("agent-activity-more")).toBeNull();
      unmount();

      // Two tasks, "+1 more" and "Watching 3": 2 × 120 + 70 + 90 = 400.
      layOutTray(420);
      renderTray();
      expect(screen.getAllByRole("button", { name: /^Running / })).toHaveLength(2);
      const more = screen.getByRole("button", { name: "+1 more running task" });
      expect(more).toHaveTextContent("+1 more");
      expect(within(more).queryByTestId("agent-activity-new")).toBeNull();
      expect(screen.getByRole("button", { name: "Watching 3 sources" })).toBeInTheDocument();
    });

    it("shows the newest-started task first and hides the oldest", () => {
      layOutTray(200);
      mockAgentTasks([
        task({
          id: "old",
          title: "Oldest",
          running: true,
          spinning: true,
          last_moved_at: NOW_S - 600,
        }),
        task({
          id: "new",
          title: "Newest",
          running: true,
          spinning: true,
          last_moved_at: NOW_S - 60,
        }),
      ]);
      renderTray();
      expect(screen.getByRole("button", { name: "Newest" })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Oldest" })).toBeNull();
    });

    it("gives +N more the new-task dot when it hides a task an automation filed", async () => {
      mockAutomations([automation({ id: "g1" })]);
      vi.mocked(listScheduledTaskRuns).mockResolvedValue([run({ id: "f1", added: false })]);
      mockAgentTasks([
        task({ id: "r1", title: "Running 1", running: true, spinning: true }),
        task({ id: "f1", title: "Filed one" }),
      ]);
      // One task, "+1 more" and the Gmail chip: 120 + 70 + 80.
      layOutTray(280);
      renderTray();
      const more = await screen.findByRole("button", {
        name: "+1 more task, including a new one",
      });
      expect(within(more).getByTestId("agent-activity-new")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Running 1" })).toBeInTheDocument();
    });

    it("lists every running task with its step in the Working on menu, and opens one", async () => {
      const rows = [1, 2, 3].map((n) =>
        task({
          id: `r${n}`,
          title: `Running ${n}`,
          running: true,
          spinning: true,
          step: `Step ${n}`,
        }),
      );
      mockAgentTasks(rows);
      layOutTray(250);
      renderTray("chat-1");
      const clicker = user();
      await clicker.click(screen.getByRole("button", { name: "+2 more running tasks" }));
      const menu = await screen.findByRole("menu");
      expect(within(menu).getByText("Working on 3")).toBeInTheDocument();
      const items = within(menu).getAllByRole("menuitem");
      expect(items.map((item) => item.textContent)).toEqual([
        "Running 1Step 1",
        "Running 2Step 2",
        "Running 3Step 3",
      ]);
      await clicker.click(items[2]);
      expect(openGlobalTask).toHaveBeenCalledWith(rows[2], expect.any(Function), "chat-1");
    });

    it("lists each source with when it was checked, and links to Automations", async () => {
      layOutTray(150);
      mockAutomations([
        automation({ id: "g1", lastCheckedAt: NOW_S - 120 }),
        automation({ id: "g2", name: "Busy", checking: true }),
      ]);
      renderTray();
      const trigger = screen.getByRole("button", { name: "Watching 2 sources, checking" });
      // A source being checked spins the merged chip.
      expect(within(trigger).getByTestId("running-dot")).toBeInTheDocument();
      const clicker = user();
      await clicker.click(trigger);
      const menu = await screen.findByRole("menu");
      expect(within(menu).getByText("Watching 2")).toBeInTheDocument();
      const sources = within(menu).getAllByTestId("agent-activity-menu-source");
      expect(sources.map((item) => item.textContent)).toEqual([
        "Gmail emails2 min ago",
        "BusyChecking now",
      ]);
      fireEvent.pointerEnter(sources[0], { pointerType: "mouse" });
      const card = await screen.findByTestId("agent-activity-watch-card");
      expect(card).toHaveTextContent("Gmail emails");
      expect(card).toHaveTextContent("Last checked 2 min ago");
      await clicker.click(within(menu).getByRole("menuitem", { name: "Manage in Automations" }));
      expect(navigate).toHaveBeenCalledWith("/automations");
    });

    it("shows an eye on Watching N while no source is being checked", () => {
      layOutTray(100);
      mockAutomations([automation({ id: "g1" }), automation({ id: "g2", name: "More mail" })]);
      renderTray();
      const trigger = screen.getByRole("button", { name: "Watching 2 sources" });
      expect(within(trigger).queryByTestId("running-dot")).toBeNull();
      expect(trigger.querySelector("svg")).not.toBeNull();
    });

    it("names a merged chip by its visible label first", async () => {
      vi.mocked(useIsMobileViewport).mockReturnValue(true);
      mockAutomations([automation({ id: "g1" })]);
      vi.mocked(listScheduledTaskRuns).mockResolvedValue([
        run({ id: "f1", added: false }),
        run({ id: "f2", added: false }),
      ]);
      mockAgentTasks([
        task({ id: "r1", title: "Running 1", running: true, spinning: true }),
        task({ id: "f1", title: "Filed one" }),
        task({ id: "f2", title: "Filed two" }),
      ]);
      layOutTray(200);
      renderTray();
      const chip = await screen.findByRole("button", {
        name: "1 running, 3 tasks, including new ones",
      });
      expect(chip).toHaveTextContent("1 running");
    });

    it("names a chip of just-filed tasks N new tasks", async () => {
      vi.mocked(useIsMobileViewport).mockReturnValue(true);
      mockAutomations([automation({ id: "g1" })]);
      vi.mocked(listScheduledTaskRuns).mockResolvedValue([
        run({ id: "f1", added: false }),
        run({ id: "f2", added: false }),
      ]);
      mockAgentTasks([
        task({ id: "f1", title: "Filed one" }),
        task({ id: "f2", title: "Filed two" }),
      ]);
      layOutTray(200);
      renderTray();
      const chip = await screen.findByRole("button", { name: "2 new tasks" });
      expect(chip).toHaveTextContent("2 new");
    });

    it("keeps the fit while a merged chip's menu is open, and fits again once it closes", async () => {
      const rows = [1, 2, 3].map((n) =>
        task({ id: `r${n}`, title: `Running ${n}`, running: true, spinning: true }),
      );
      mockAgentTasks(rows);
      layOutTray(250);
      const { rerender, client } = renderTray();
      const clicker = user();
      await clicker.click(screen.getByRole("button", { name: "+2 more running tasks" }));
      await screen.findByRole("menu");
      // The row widens and the list re-reads while the menu is open: the chips stay put.
      layOutTray(1000);
      mockAgentTasks([...rows]);
      const tray = (
        <QueryClientProvider client={client}>
          <AgentActivityTray boardId={BOARD} conversationId={null} />
        </QueryClientProvider>
      );
      rerender(tray);
      expect(screen.getByTestId("agent-activity-more")).toBeInTheDocument();
      await clicker.keyboard("{Escape}");
      await waitFor(() => expect(screen.queryByTestId("agent-activity-more")).toBeNull());
      expect(screen.getAllByRole("button", { name: /^Running / })).toHaveLength(3);
    });

    it("leaves out the task group when there are no tasks", () => {
      layOutTray(1000);
      mockAutomations([automation({ id: "g1" }), automation({ id: "g2", name: "More mail" })]);
      renderTray();
      expect(screen.queryByTestId("agent-activity-tasks")).toBeNull();
      expect(screen.getByTestId("agent-activity-sources")).toHaveClass("ml-auto");
    });

    it("on a phone shows just N running and Watching N", async () => {
      vi.mocked(useIsMobileViewport).mockReturnValue(true);
      mockAgentTasks(
        [1, 2, 3].map((n) =>
          task({ id: `r${n}`, title: `Running ${n}`, running: true, spinning: true }),
        ),
      );
      mockAutomations([automation({ id: "g1" }), automation({ id: "g2", name: "More mail" })]);
      // Room for "+N more" beside two tasks, which a phone doesn't use.
      layOutTray(500);
      renderTray();
      expect(screen.queryAllByRole("button", { name: /^Running / })).toHaveLength(0);
      expect(screen.queryByTestId("agent-activity-more")).toBeNull();
      const running = screen.getByRole("button", { name: "3 running tasks" });
      expect(running).toHaveTextContent("3 running");
      expect(within(running).getByTestId("running-dot")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Watching 2 sources" })).toBeInTheDocument();
      await user().click(running);
      const menu = await screen.findByRole("menu");
      expect(within(menu).getAllByRole("menuitem")).toHaveLength(3);
    });
  });

  it("does not count a task an automation filed more than a day ago as just filed", async () => {
    mockAutomations([automation({ id: "g1" })]);
    vi.mocked(listScheduledTaskRuns).mockResolvedValue([
      run({ id: "old", added: false, agoS: 25 * 60 * 60 }),
    ]);
    mockAgentTasks([task({ id: "old", title: "Filed long ago" })]);
    renderTray();
    await waitFor(() => expect(listScheduledTaskRuns).toHaveBeenCalled());
    expect(screen.queryByRole("button", { name: "Filed long ago" })).toBeNull();
    expect(screen.queryByTestId("agent-activity-new")).toBeNull();
  });

  it("shows a watch with its source icon, name and age", () => {
    mockAutomations([automation({ id: "g1", name: "Gmail emails", lastCheckedAt: NOW_S - 240 })]);
    renderTray();
    const watch = screen.getByTestId("agent-activity-watch");
    expect(within(watch).getByText("Gmail emails")).toBeInTheDocument();
    expect(within(watch).getByText("4m")).toBeInTheDocument();
    // The accessible name also carries the visible age, so a screen reader hears what is shown.
    expect(screen.getByRole("button", { name: "Gmail emails, checked 4m ago" })).toBe(watch);
    expect(within(watch).queryByTestId("running-dot")).toBeNull();
  });

  it("opens the watch's automation, with its runs, from its chip", async () => {
    mockAutomations([automation({ id: "g 1", name: "Gmail emails", lastCheckedAt: NOW_S - 240 })]);
    renderTray();
    await userEvent.click(screen.getByRole("button", { name: "Gmail emails, checked 4m ago" }));
    expect(navigate).toHaveBeenCalledWith("/automations/g%201");
  });

  it("shows the spinner in place of the icon and no age while a check runs", () => {
    mockAutomations([automation({ id: "g1", checking: true, lastCheckedAt: NOW_S - 240 })]);
    renderTray();
    const watch = screen.getByTestId("agent-activity-watch");
    expect(within(watch).getByTestId("running-dot")).toBeInTheDocument();
    expect(within(watch).queryByText("4m")).toBeNull();
    expect(screen.getByRole("button", { name: "Gmail emails, checking" })).toBe(watch);
  });

  it("shows a scheduled watch of a source beside an event watch", () => {
    mockAutomations([
      automation({ id: "g1", name: "Gmail emails", lastCheckedAt: NOW_S - 240 }),
      automation({
        id: "s1",
        name: "Weekday Slack watch",
        prompt: "Check my Slack for work I need to do.",
        sessionMode: "new",
        rrule: "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9,13,17;BYMINUTE=0",
        lastCheckedAt: null,
        lastRunAt: NOW_S - 120,
        nextRunAt: "2026-12-31T17:00:00Z",
      }),
    ]);
    renderTray();
    const watches = screen.getAllByTestId("agent-activity-watch");
    expect(watches.map((watch) => watch.textContent)).toEqual([
      "Gmail emails4m",
      "Weekday Slack watch2m",
    ]);
    expect(screen.getByRole("button", { name: "Weekday Slack watch, checked 2m ago" })).toBe(
      watches[1],
    );
  });

  it("counts a scheduled watch in Watching N on a phone", () => {
    vi.mocked(useIsMobileViewport).mockReturnValue(true);
    mockAutomations([
      automation({ id: "g1" }),
      automation({
        id: "s1",
        name: "Weekday Slack watch",
        prompt: "Check my Slack.",
        sessionMode: "new",
        rrule: "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        lastRunStatus: "running",
      }),
    ]);
    // Too narrow for both source chips, so a phone merges them.
    layOutTray(120);
    renderTray();
    const watching = screen.getByRole("button", { name: "Watching 2 sources, checking" });
    expect(within(watching).getByTestId("running-dot")).toBeInTheDocument();
  });

  it("leaves out automations of other agents, and shows one that reads no source", () => {
    mockAutomations([
      automation({ id: "other", name: "Elsewhere", omniAgentId: OTHER_BOARD }),
      automation({
        id: "plain",
        name: "Daily report",
        prompt: "Summarize the week.",
        nextRunAt: "2026-12-31T17:00:00Z",
      }),
    ]);
    renderTray();
    expect(screen.getAllByTestId("agent-activity-watch").map((chip) => chip.textContent)).toEqual([
      "Daily report4m",
    ]);
  });

  it("marks a task an automation filed with a dot until the person opens it", async () => {
    mockAutomations([automation({ id: "g1" })]);
    vi.mocked(listScheduledTaskRuns).mockResolvedValue([run({ id: "t9", added: false })]);
    mockAgentTasks([task({ id: "t9", title: "Fix the composer draft" })]);
    renderTray();
    const chip = await screen.findByRole("button", { name: "Fix the composer draft" });
    expect(
      within(chip.parentElement as HTMLElement).getByTestId("agent-activity-new"),
    ).toBeInTheDocument();
    // Opening it in this browser clears its dot and takes it out of the tray.
    act(() => markTaskOpened("t9"));
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Fix the composer draft" })).toBeNull(),
    );
  });

  it("puts task chips left of source chips", async () => {
    mockAutomations([automation({ id: "g1", name: "Omnigent PagerDuty on-call investigator" })]);
    vi.mocked(listScheduledTaskRuns).mockResolvedValue([run({ id: "t9", added: false })]);
    mockAgentTasks([
      task({ id: "t9", title: "Fix the composer draft" }),
      task({ id: "r1", title: "Find why the stall happens", running: true, spinning: true }),
    ]);
    renderTray();
    const tasks = await screen.findByTestId("agent-activity-tasks");
    const sources = screen.getByTestId("agent-activity-sources");
    expect(within(tasks).getByRole("button", { name: "Find why the stall happens" })).toBeVisible();
    // The filed task arrives once the watch's runs load.
    expect(
      await within(tasks).findByRole("button", { name: "Fix the composer draft" }),
    ).toBeVisible();
    expect(within(sources).getByTestId("agent-activity-watch")).toHaveTextContent(
      "Omnigent PagerDuty on-c…",
    );
    expect(within(sources).getAllByRole("button")).toEqual([
      within(sources).getByTestId("agent-activity-watch"),
    ]);
    // The task group comes before the source group in the DOM, which is the left-to-right order.
    expect(tasks.compareDocumentPosition(sources) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("does not mark a task a run only added to, or one filed on another board", async () => {
    mockAutomations([automation({ id: "g1" })]);
    vi.mocked(listScheduledTaskRuns).mockResolvedValue([
      run({ id: "added", added: true }),
      run({ id: "elsewhere", added: false, projectId: OTHER_BOARD }),
    ]);
    mockAgentTasks([
      task({ id: "added", title: "Already open", running: true, spinning: true }),
      task({ id: "elsewhere", title: "Other board" }),
    ]);
    renderTray();
    await screen.findByRole("button", { name: "Already open" });
    expect(screen.queryByTestId("agent-activity-new")).toBeNull();
    expect(screen.queryByRole("button", { name: "Other board" })).toBeNull();
  });

  it("gives a scheduled automation that reads no source a clock chip with its name and last run", () => {
    mockAutomations([scheduled({ id: "s1", name: "Every 15 minutes", lastRunAt: NOW_S - 120 })]);
    renderTray();
    const chip = screen.getByTestId("agent-activity-watch");
    expect(chip.textContent).toBe("Every 15 minutes2m");
    expect(chip.querySelector(".lucide-clock")).not.toBeNull();
    expect(within(chip).queryByTestId("running-dot")).toBeNull();
  });

  it("cuts a long name short on the chip and shows it in full in the hover card", async () => {
    mockAutomations([
      automation({
        id: "g1",
        name: "Omnigent PagerDuty on-call investigator",
        lastCheckedAt: NOW_S - 240,
      }),
    ]);
    renderTray();
    const chip = screen.getByTestId("agent-activity-watch");
    expect(chip.textContent).toBe("Omnigent PagerDuty on-c…4m");
    fireEvent.pointerEnter(chip, { pointerType: "mouse" });
    const card = await screen.findByTestId("agent-activity-watch-card");
    expect(card).toHaveTextContent("Omnigent PagerDuty on-call investigator");
    expect(card).toHaveTextContent("4 min ago");
  });

  it("shows an idle automation's schedule, last check, next run and a link in its hover card", async () => {
    mockAutomations([
      scheduled({
        id: "s1",
        name: "Summarize pasted list",
        lastRunAt: NOW_S - 120,
        nextRunAt: new Date((NOW_S + 600) * 1000).toISOString(),
      }),
    ]);
    renderTray();
    fireEvent.pointerEnter(screen.getByTestId("agent-activity-watch"), { pointerType: "mouse" });
    const card = await screen.findByTestId("agent-activity-watch-card");
    expect(card).toHaveTextContent("Summarize pasted list");
    expect(card).toHaveTextContent("Every 15 minutes");
    expect(card).toHaveTextContent("Last checked 2 min ago · next run in 10 mins");
    expect(card.querySelector(".lucide-clock")).not.toBeNull();
    expect(card).not.toHaveTextContent("New matches");
    fireEvent.click(within(card).getByRole("button", { name: "Open automation" }));
    expect(navigate).toHaveBeenCalledWith("/automations/s1");
  });

  it("says Checking now in a running automation's hover card, with no next run", async () => {
    mockAutomations([scheduled({ id: "s1", name: "Busy sweep", lastRunStatus: "running" })]);
    renderTray();
    fireEvent.pointerEnter(screen.getByTestId("agent-activity-watch"), { pointerType: "mouse" });
    const card = await screen.findByTestId("agent-activity-watch-card");
    expect(card).toHaveTextContent("Checking now");
    expect(card).not.toHaveTextContent("next run");
    expect(within(card).getByTestId("running-dot")).toBeInTheDocument();
  });

  it("says where a watch's matches go, and why its last check failed", async () => {
    mockAutomations([
      automation({
        id: "g1",
        lastRunStatus: "failed",
        lastRunErrorCode: null,
        omniAgent: { id: BOARD, name: "Inbox Helper", builtin: null, canManage: true },
      }),
    ]);
    renderTray();
    fireEvent.pointerEnter(screen.getByTestId("agent-activity-watch"), { pointerType: "mouse" });
    const card = await screen.findByTestId("agent-activity-watch-card");
    expect(card).toHaveTextContent("New matches become tasks on Inbox Helper's board");
    expect(card).toHaveTextContent("Last check failed: Run failed.");
  });

  it("gives a scheduled sweep of several sources the clock, and a sweep of one its source", () => {
    mockAutomations([
      scheduled({
        id: "sweep",
        name: "Find work from connected sources",
        prompt: "Check Slack, Gmail and GitHub for work I need to do.",
      }),
      scheduled({ id: "one", name: "Weekday Slack watch", prompt: "Check my Slack." }),
    ]);
    renderTray();
    const [sweep, one] = screen.getAllByTestId("agent-activity-watch");
    expect(sweep).toHaveTextContent("Find work from connecte…");
    expect(sweep.querySelector(".lucide-clock")).not.toBeNull();
    expect(one).toHaveTextContent("Weekday Slack watch");
    expect(one.querySelector(".lucide-clock")).toBeNull();
    expect(one.querySelector("svg")).not.toBeNull();
  });

  it("gives a paused, finished or unscheduled automation no chip", () => {
    mockAutomations([
      scheduled({ id: "paused", name: "Paused sweep", state: "paused", nextRunAt: null }),
      scheduled({ id: "once", name: "Ran once", rrule: "FREQ=DAILY;COUNT=1", nextRunAt: null }),
      scheduled({ id: "none", name: "No schedule", rrule: null, nextRunAt: null }),
    ] as ScheduledTask[]);
    renderTray();
    expect(screen.queryByTestId("agent-activity-watch")).toBeNull();
  });

  it("spins a scheduled automation's chip in place of its last run while the run goes", () => {
    mockAutomations([
      scheduled({
        id: "s1",
        name: "Every 15 minutes",
        lastRunAt: NOW_S - 120,
        lastRunStatus: "running",
      }),
    ]);
    renderTray();
    const chip = screen.getByTestId("agent-activity-watch");
    expect(within(chip).getByTestId("running-dot")).toBeInTheDocument();
    expect(chip.textContent).toBe("Every 15 minutes");
  });

  it("shows an automation the agent creates without a remount, once the list is refreshed", async () => {
    // The tray reads the real list hook here, as the app does, so a refresh of that list shows.
    const actual = await vi.importActual<typeof AutomationsModule>(
      "@/projectHome/FactoryProjectAutomations",
    );
    vi.mocked(useFiledAutomations).mockImplementation(actual.useFiledAutomations);
    vi.mocked(listScheduledTasks).mockResolvedValue([]);
    const { client } = renderTray();
    await waitFor(() => expect(listScheduledTasks).toHaveBeenCalled());
    expect(screen.queryByTestId("agent-activity-tray")).toBeNull();

    // The server pushes automations_changed when the agent's tool creates the automation, and
    // the session updates stream answers it by invalidating the list.
    vi.mocked(listScheduledTasks).mockResolvedValue([
      scheduled({ id: "new", name: "Every 15 minutes" }),
    ]);
    await act(() => client.invalidateQueries({ queryKey: SCHEDULED_TASKS_KEY }));
    expect(await screen.findByRole("button", { name: "Every 15 minutes" })).toBeInTheDocument();
  });
});
