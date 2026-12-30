import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { GlobalTask } from "@/lib/globalTasksApi";
import type { ScheduledTask, ScheduledTaskRun } from "@/lib/scheduledTasksApi";
import { openGlobalTask } from "@/pages/globalTasks/openGlobalTask";
import { resetOpenedTasksForTesting, markTaskOpened } from "@/store/taskOpened";
import { useFiledAutomations } from "@/projectHome/FactoryProjectAutomations";
import { useAgentTasks } from "@/shell/agentTasks/AgentTasksPanel";
import { useBoardAgent } from "@/shell/agentTasks/useBoardAgent";
import { listScheduledTaskRuns } from "@/lib/scheduledTasksApi";
import { getSession, stopSession } from "@/lib/sessionsApi";
import { AgentActivityTray } from "./AgentActivityTray";

vi.mock("@/shell/agentTasks/AgentTasksPanel", () => ({ useAgentTasks: vi.fn() }));
vi.mock("@/shell/agentTasks/useBoardAgent", () => ({ useBoardAgent: vi.fn() }));
vi.mock("@/projectHome/FactoryProjectAutomations", () => ({ useFiledAutomations: vi.fn() }));
vi.mock("@/lib/scheduledTasksApi", async () => ({
  ...(await vi.importActual<Record<string, unknown>>("@/lib/scheduledTasksApi")),
  listScheduledTaskRuns: vi.fn(),
}));
vi.mock("@/lib/sessionsApi", () => ({ getSession: vi.fn(), stopSession: vi.fn() }));
vi.mock("@/pages/globalTasks/openGlobalTask", () => ({ openGlobalTask: vi.fn() }));
vi.mock("@/lib/routing", () => ({ useNavigate: () => vi.fn() }));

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

function run(ticket: { id: string; added: boolean; projectId?: string }): ScheduledTaskRun {
  return {
    agentTicket: {
      id: ticket.id,
      number: 1,
      title: "Filed",
      added: ticket.added,
      projectId: ticket.projectId ?? BOARD,
    },
  } as unknown as ScheduledTaskRun;
}

function mockAgentTasks(rows: GlobalTask[]) {
  vi.mocked(useAgentTasks).mockReturnValue({ data: { data: rows } } as never);
}

function mockAutomations(tasks: ScheduledTask[]) {
  vi.mocked(useFiledAutomations).mockReturnValue({ tasks } as never);
}

function renderTray() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AgentActivityTray boardId={BOARD} />
    </QueryClientProvider>,
  );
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
  vi.clearAllMocks();
});

describe("AgentActivityTray", () => {
  it("renders nothing when nothing is running and nothing is watched", () => {
    renderTray();
    expect(screen.queryByTestId("agent-activity-tray")).toBeNull();
  });

  it("does not show a done task or a task without a running flag", () => {
    mockAgentTasks([
      task({ id: "d", title: "Finished", state: "done", running: true }),
      task({ id: "q", title: "Queued" }),
    ]);
    renderTray();
    expect(screen.queryByTestId("agent-activity-tray")).toBeNull();
  });

  it("shows one chip per running task, with the spinner and a truncating title", () => {
    mockAgentTasks([
      task({ id: "r1", title: "Find why the stall happens", running: true, step: "Reading logs" }),
      task({ id: "r2", title: "Drop the card", running: true }),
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
        step: "Reading the coordinator logs",
        worker_session_ids: ["w1"],
        sub_tasks: [
          task({ id: "s1", title: "Reproduce the stall", state: "done" }),
          task({ id: "s2", title: "Find the drop point", running: true }),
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
    const row = task({ id: "r1", title: "Find why the stall happens", running: true });
    mockAgentTasks([row]);
    renderTray();
    await hoverChip("Find why the stall happens");
    fireEvent.click(await screen.findByRole("button", { name: "Open task" }));
    expect(openGlobalTask).toHaveBeenCalledWith(row, expect.any(Function));
  });

  it("Stop asks the running worker sessions to stop", async () => {
    mockAgentTasks([
      task({
        id: "r1",
        title: "Find why the stall happens",
        running: true,
        worker_session_ids: ["w1", "w2"],
      }),
    ]);
    vi.mocked(getSession).mockImplementation(
      async (id: string) =>
        ({ id, status: id === "w1" ? "running" : "idle", createdAt: NOW_S }) as never,
    );
    renderTray();
    await hoverChip("Find why the stall happens");
    fireEvent.click(await screen.findByRole("button", { name: "Stop" }));
    await waitFor(() => expect(stopSession).toHaveBeenCalledWith("w1"));
    expect(stopSession).not.toHaveBeenCalledWith("w2");
  });

  it("shows a watch with its source icon, name and age", () => {
    mockAutomations([automation({ id: "g1", name: "Gmail emails", lastCheckedAt: NOW_S - 240 })]);
    renderTray();
    const watch = screen.getByTestId("agent-activity-watch");
    expect(within(watch).getByText("Gmail emails")).toBeInTheDocument();
    expect(within(watch).getByText("4m")).toBeInTheDocument();
    expect(within(watch).queryByTestId("running-dot")).toBeNull();
  });

  it("shows the spinner in place of the icon and no age while a check runs", () => {
    mockAutomations([automation({ id: "g1", checking: true, lastCheckedAt: NOW_S - 240 })]);
    renderTray();
    const watch = screen.getByTestId("agent-activity-watch");
    expect(within(watch).getByTestId("running-dot")).toBeInTheDocument();
    expect(within(watch).queryByText("4m")).toBeNull();
  });

  it("leaves out watches of other agents and automations that aren't triggers", () => {
    mockAutomations([
      automation({ id: "other", name: "Elsewhere", omniAgentId: OTHER_BOARD }),
      automation({ id: "plain", name: "Daily report", prompt: "Summarize the week." }),
    ]);
    renderTray();
    expect(screen.queryByTestId("agent-activity-tray")).toBeNull();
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

  it("does not mark a task a run only added to, or one filed on another board", async () => {
    mockAutomations([automation({ id: "g1" })]);
    vi.mocked(listScheduledTaskRuns).mockResolvedValue([
      run({ id: "added", added: true }),
      run({ id: "elsewhere", added: false, projectId: OTHER_BOARD }),
    ]);
    mockAgentTasks([
      task({ id: "added", title: "Already open", running: true }),
      task({ id: "elsewhere", title: "Other board" }),
    ]);
    renderTray();
    await screen.findByRole("button", { name: "Already open" });
    expect(screen.queryByTestId("agent-activity-new")).toBeNull();
    expect(screen.queryByRole("button", { name: "Other board" })).toBeNull();
  });
});
