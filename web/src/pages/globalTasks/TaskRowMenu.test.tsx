// A task row's ⋯ runs the same state moves as the task's State picker, and a click in it never opens the task.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type * as FactoryApi from "@/lib/factoryApi";
import { type FactoryStage, factoryKeys } from "@/lib/factoryApi";
import type * as GlobalTasksApi from "@/lib/globalTasksApi";
import { type GlobalTask, globalTaskKeys } from "@/lib/globalTasksApi";

import { TaskList, TaskRow } from "./TaskList";
import { usePrefetchTaskRowMoves } from "./TaskRowMenu";
import { groupTasks } from "./taskGrouping";

const { getFactorySettings, updateTicket, transitionGlobalTask, toast } = vi.hoisted(() => ({
  getFactorySettings: vi.fn(),
  updateTicket: vi.fn(),
  transitionGlobalTask: vi.fn(),
  toast: Object.assign(vi.fn(), { error: vi.fn(), success: vi.fn() }),
}));
vi.mock("@/lib/factoryApi", async (importOriginal) => ({
  ...(await importOriginal<typeof FactoryApi>()),
  getFactorySettings,
  updateTicket,
}));
vi.mock("@/lib/globalTasksApi", async (importOriginal) => ({
  ...(await importOriginal<typeof GlobalTasksApi>()),
  transitionGlobalTask,
}));
vi.mock("sonner", () => ({ toast }));

const ME = "me@example.com";
const EDIT = 2;

const STAGES: FactoryStage[] = [
  { id: "todo", name: "To do", is_complete: false, outcome: null },
  { id: "doing", name: "Doing", is_complete: false, outcome: null },
  { id: "done", name: "Done", is_complete: true, outcome: "done" },
  { id: "dropped", name: "Canceled", is_complete: true, outcome: "cancelled" },
];

function task(overrides: Partial<GlobalTask> = {}): GlobalTask {
  return {
    id: "t-1",
    number: 1,
    project_id: "p-1",
    project_name: "Omni",
    title: "Plan the trip",
    latest_update: "",
    stage: { id: "doing", name: "Doing", is_complete: false, outcome: null },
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
    needs_you: false,
    needs_human: null,
    mine: true,
    stuck: false,
    ...overrides,
  } as GlobalTask;
}

function settings(permissionLevel: number) {
  return { stages: { stages: STAGES }, permission_level: permissionLevel } as never;
}

function renderRow(row: GlobalTask, viewerId: string | null = ME) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <TaskRow task={row} onOpen={() => undefined} context={{ viewerId }} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function openMenu(row: GlobalTask) {
  await userEvent.click(screen.getByRole("button", { name: `Actions for ${row.title}` }));
}

beforeEach(() => {
  getFactorySettings.mockResolvedValue(settings(EDIT));
  updateTicket.mockResolvedValue({});
  transitionGlobalTask.mockResolvedValue({});
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("TaskRowMenu", () => {
  it("lists a requester's open-task moves: mark done and cancel", async () => {
    renderRow(task());
    await openMenu(task());
    expect(await screen.findByRole("menuitem", { name: /Mark done/ })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /Cancel task…/ })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /Reopen/ })).toBeNull();
  });

  it("gives a non-requester no cancel", async () => {
    renderRow(task(), "other@example.com");
    await openMenu(task());
    expect(await screen.findByRole("menuitem", { name: /Mark done/ })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /Cancel task/ })).toBeNull();
  });

  it("offers only reopen on a finished task", async () => {
    const finished = task({
      stage: { id: "done", name: "Done", is_complete: true, outcome: "done" },
    });
    renderRow(finished);
    await openMenu(finished);
    expect(await screen.findByRole("menuitem", { name: /Reopen/ })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /Mark done/ })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: /Cancel task/ })).toBeNull();
  });

  it("says so when the viewer cannot edit the board", async () => {
    getFactorySettings.mockResolvedValue(settings(0));
    renderRow(task());
    await openMenu(task());
    expect(await screen.findByRole("menuitem", { name: /No moves for you/ })).toBeInTheDocument();
  });

  it("marks a task done and offers Undo back to the stage it was in", async () => {
    renderRow(task());
    await openMenu(task());
    await userEvent.click(await screen.findByRole("menuitem", { name: /Mark done/ }));
    await waitFor(() =>
      expect(updateTicket).toHaveBeenCalledWith("p-1", "t-1", { stage_id: "done" }),
    );
    await waitFor(() => expect(toast).toHaveBeenCalledWith("Marked done", expect.anything()));

    const [, options] = toast.mock.calls[0] as [string, { action: { onClick: () => void } }];
    updateTicket.mockClear();
    options.action.onClick();
    await waitFor(() =>
      expect(updateTicket).toHaveBeenCalledWith("p-1", "t-1", { stage_id: "doing" }),
    );
  });

  it("opens with its moves on the first tap once the list has read its boards", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const row = task();
      function ListedRow() {
        usePrefetchTaskRowMoves([row, task({ id: "t-2" })]);
        return <TaskRow task={row} onOpen={() => undefined} context={{ viewerId: ME }} />;
      }
      render(
        <QueryClientProvider client={client}>
          <MemoryRouter>
            <ListedRow />
          </MemoryRouter>
        </QueryClientProvider>,
      );
      // One read for the board both rows are on, before anyone taps.
      await waitFor(() => expect(getFactorySettings).toHaveBeenCalledTimes(1));
      // Past react-query's default 30 s staleness, a tap still reads nothing new.
      await vi.advanceTimersByTimeAsync(31_000);
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.click(screen.getByRole("button", { name: `Actions for ${row.title}` }));
      expect(screen.queryByRole("menuitem", { name: /Loading/ })).toBeNull();
      expect(screen.getByRole("menuitem", { name: /Mark done/ })).toBeInTheDocument();
      await vi.advanceTimersByTimeAsync(0);
      expect(getFactorySettings).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("reads a done-only board's stages only once Done is open", async () => {
    const doneOnly = task({
      id: "t-done",
      project_id: "p-done",
      title: "Booked the hotel",
      state: "done",
      stage: { id: "done", name: "Done", is_complete: true, outcome: "done" },
    });
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter>
          <TaskList
            groups={groupTasks([task(), doneOnly], "state")}
            grouping="state"
            onOpen={() => undefined}
            context={{ viewerId: ME }}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(getFactorySettings).toHaveBeenCalledWith("p-1"));
    await new Promise<void>((resolve) => {
      setTimeout(resolve, 0);
    });
    expect(getFactorySettings).not.toHaveBeenCalledWith("p-done");

    await userEvent.click(screen.getByRole("button", { name: /^Done, / }));
    await waitFor(() => expect(getFactorySettings).toHaveBeenCalledWith("p-done"));
  });

  it("keeps the moves it read when a later read of the board fails", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    client.setQueryData(factoryKeys.settings("p-1"), settings(EDIT));
    getFactorySettings.mockRejectedValue(new Error("offline"));
    await client.refetchQueries({ queryKey: factoryKeys.settings("p-1") });
    const state = client.getQueryState(factoryKeys.settings("p-1"));
    expect(state?.status).toBe("error");
    expect(state?.data).toBeDefined();

    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <TaskRow task={task()} onOpen={() => undefined} context={{ viewerId: ME }} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await openMenu(task());
    expect(await screen.findByRole("menuitem", { name: /Mark done/ })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /Couldn’t load moves/ })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: /Loading/ })).toBeNull();
  });

  it("still opens with its moves after the cache would have dropped an unwatched read", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const row = task();
      function ListedRow() {
        usePrefetchTaskRowMoves([row]);
        return <TaskRow task={row} onOpen={() => undefined} context={{ viewerId: ME }} />;
      }
      render(
        <QueryClientProvider client={client}>
          <MemoryRouter>
            <ListedRow />
          </MemoryRouter>
        </QueryClientProvider>,
      );
      await waitFor(() => expect(getFactorySettings).toHaveBeenCalledTimes(1));
      // Past the cache's 5-minute drop for a query nobody watches.
      await vi.advanceTimersByTimeAsync(6 * 60_000);
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.click(screen.getByRole("button", { name: `Actions for ${row.title}` }));
      expect(screen.queryByRole("menuitem", { name: /Loading/ })).toBeNull();
      expect(screen.getByRole("menuitem", { name: /Mark done/ })).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("reads a sub-task's board too", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    function Listed() {
      usePrefetchTaskRowMoves([task({ sub_tasks: [task({ id: "t-sub", project_id: "p-2" })] })]);
      return null;
    }
    render(
      <QueryClientProvider client={client}>
        <Listed />
      </QueryClientProvider>,
    );
    await waitFor(() => expect(getFactorySettings).toHaveBeenCalledWith("p-2"));
    expect(getFactorySettings).toHaveBeenCalledWith("p-1");
  });

  it("shows loading, not an error, while a read that failed ahead is tried again", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    getFactorySettings.mockRejectedValueOnce(new Error("offline"));
    const row = task();
    function ListedRow() {
      usePrefetchTaskRowMoves([row]);
      return <TaskRow task={row} onOpen={() => undefined} context={{ viewerId: ME }} />;
    }
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <ListedRow />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() =>
      expect(client.getQueryState(factoryKeys.settings("p-1"))?.status).toBe("error"),
    );
    let finish: (value: unknown) => void = () => undefined;
    getFactorySettings.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    await openMenu(row);
    expect(screen.getByRole("menuitem", { name: /Loading/ })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /Couldn’t load moves/ })).toBeNull();
    finish(settings(EDIT));
    expect(await screen.findByRole("menuitem", { name: /Mark done/ })).toBeInTheDocument();
  });

  it("sits at the end of a narrow row's second line, with a phone-sized hit area", () => {
    // A row with no "+N more", where the ⋯ used to follow the time.
    renderRow(task());
    const trigger = screen.getByRole("button", { name: "Actions for Plan the trip" });
    expect(trigger).toHaveClass("mobile-hit-area");
    const slot = trigger.closest("span.size-6");
    expect(slot).toHaveClass("@max-[640px]:ml-auto");
    expect(screen.queryByTestId("task-row-more-questions-meta-t-1")).toBeNull();
    // Last on the line, after the time.
    expect(slot?.previousElementSibling).toBe(screen.getByTestId("task-row-when-t-1"));
    expect(slot?.nextElementSibling).toBeNull();
  });

  it("opens the cancel confirm instead of writing, and a click in the menu does not open the task", async () => {
    const onOpen = vi.fn();
    const row = task();
    render(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <MemoryRouter>
          <TaskRow task={row} onOpen={onOpen} context={{ viewerId: ME }} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await openMenu(row);
    await userEvent.click(await screen.findByRole("menuitem", { name: /Cancel task…/ }));
    expect(await screen.findByRole("dialog", { name: "Cancel this task?" })).toBeInTheDocument();
    expect(updateTicket).not.toHaveBeenCalled();
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("completes a queued or budget-paused agent lifecycle task via transitionGlobalTask and invalidates list + detail", async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(client, "invalidateQueries");
    const row = task({
      id: "omni-task-1",
      project_id: "agent-1",
      agent_id: "agent-1",
      lifecycle_state: "queued",
      started: false,
      stage: { id: "queued", name: "Queued", is_complete: false, outcome: null },
    });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <TaskRow task={row} onOpen={() => undefined} context={{ viewerId: ME }} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await openMenu(row);
    await userEvent.click(await screen.findByRole("menuitem", { name: /Mark done/ }));
    await waitFor(() =>
      expect(transitionGlobalTask).toHaveBeenCalledWith("omni-task-1", {
        state: "done",
        change_summary: "Marked done",
      }),
    );
    expect(updateTicket).not.toHaveBeenCalled();
    expect(getFactorySettings).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledWith("Marked done", undefined);
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: globalTaskKeys.all });
    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: globalTaskKeys.detail("omni-task-1"),
    });
  });

  it("shows a recoverable inline alert when Mark done is rejected by the server", async () => {
    transitionGlobalTask.mockRejectedValueOnce(new Error("Task transition rejected"));
    const row = task({
      id: "omni-task-err",
      project_id: "agent-1",
      agent_id: "agent-1",
      lifecycle_state: "paused_budget",
      stage: { id: "paused_budget", name: "Paused", is_complete: false, outcome: null },
    });
    renderRow(row);
    await openMenu(row);
    await userEvent.click(await screen.findByRole("menuitem", { name: /Mark done/ }));

    const alert = await screen.findByTestId("task-row-move-error-omni-task-err");
    expect(alert).toHaveAttribute("role", "alert");
    expect(alert).toHaveTextContent("Task transition rejected");
    expect(toast.error).toHaveBeenCalledWith("Task transition rejected");

    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByTestId("task-row-move-error-omni-task-err")).toBeNull();
  });
});
