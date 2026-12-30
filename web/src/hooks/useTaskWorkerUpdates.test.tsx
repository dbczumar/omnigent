import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { Conversation } from "@/hooks/useConversations";
import type { GlobalTask } from "@/lib/globalTasksApi";
import type { SessionUpdatesFrame } from "@/lib/sessionUpdatesSocket";

const listeners = new Set<(frame: SessionUpdatesFrame) => void>();
vi.mock("@/lib/sessionUpdatesSocket", () => ({
  sessionUpdatesSocket: {
    subscribe: (listener: (frame: SessionUpdatesFrame) => void) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  },
}));

const { SidebarDataContext } = await import("@/hooks/useSidebarData");
const {
  TASK_REREAD_MIN_GAP_MS,
  TASK_STATE_COALESCE_MS,
  TASK_STEP_REFRESH_MS,
  TASK_WORKERS_WATCHED_MAX,
  taskWorkerIds,
  useTaskWorkerUpdates,
} = await import("./useTaskWorkerUpdates");

const KEY = ["global-tasks", "mine", 7] as const;

function task(id: string, fields: Partial<GlobalTask> = {}): GlobalTask {
  return {
    id,
    state: "in_progress",
    running: false,
    step: null,
    worker_session_ids: [`conv_${id}`],
    ...fields,
  } as GlobalTask;
}

function send(frame: SessionUpdatesFrame) {
  for (const listener of [...listeners]) listener(frame);
}

const row = (id: string, status: Conversation["status"], updatedAt = 1, runnerOnline = true) => ({
  id,
  status,
  updated_at: updatedAt,
  runner_online: runnerOnline,
});

let client: QueryClient;
let invalidate: ReturnType<typeof vi.spyOn>;
const register = vi.fn();
const SIDEBAR = { registerSummarySessions: register } as unknown as never;

function mount(tasks: GlobalTask[]) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <SidebarDataContext.Provider value={SIDEBAR}>{children}</SidebarDataContext.Provider>
    </QueryClientProvider>
  );
  return renderHook(({ rows }) => useTaskWorkerUpdates(KEY, rows), {
    wrapper,
    initialProps: { rows: tasks },
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  client = new QueryClient();
  invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
  register.mockClear();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  listeners.clear();
});

it("watches the workers of open tasks and their sub-tasks only", () => {
  const tasks = [
    task("a", { sub_tasks: [task("b")] }),
    task("c", { state: "done" }),
    task("d", { worker_session_ids: undefined }),
  ];
  expect(taskWorkerIds(tasks)).toEqual(["conv_a", "conv_b"]);
  const many = Array.from({ length: TASK_WORKERS_WATCHED_MAX + 5 }, (_, index) =>
    task(String(index).padStart(3, "0")),
  );
  expect(taskWorkerIds(many)).toHaveLength(TASK_WORKERS_WATCHED_MAX);

  const { unmount } = mount(tasks);
  expect(register).toHaveBeenLastCalledWith(expect.any(String), ["conv_a", "conv_b"]);
  unmount();
  expect(register).toHaveBeenLastCalledWith(expect.any(String), null);
});

it("re-reads the list soon after a worker starts or stops", () => {
  mount([task("a")]);
  send({ type: "snapshot", items: [row("conv_a", "idle")] });
  expect(invalidate).not.toHaveBeenCalled();

  send({ type: "changed", items: [row("conv_a", "running", 2)] });
  expect(invalidate).not.toHaveBeenCalled();
  vi.advanceTimersByTime(TASK_STATE_COALESCE_MS);
  expect(invalidate).toHaveBeenCalledTimes(1);
  expect(invalidate).toHaveBeenLastCalledWith(
    { queryKey: KEY, exact: true },
    { cancelRefetch: false },
  );

  // Another session's change isn't the list's.
  send({ type: "changed", items: [row("conv_other", "running", 4)] });
  vi.advanceTimersByTime(TASK_REREAD_MIN_GAP_MS);
  expect(invalidate).toHaveBeenCalledTimes(1);

  send({ type: "changed", items: [row("conv_a", "idle", 3)] });
  vi.advanceTimersByTime(TASK_STATE_COALESCE_MS);
  expect(invalidate).toHaveBeenCalledTimes(2);

  send({ type: "removed", ids: ["conv_a"] });
  vi.advanceTimersByTime(TASK_REREAD_MIN_GAP_MS);
  expect(invalidate).toHaveBeenCalledTimes(3);
});

it("folds a burst of starts and stops into one read, spaced from the last", () => {
  mount([task("a"), task("b")]);
  send({ type: "snapshot", items: [row("conv_a", "idle"), row("conv_b", "idle")] });
  send({ type: "changed", items: [row("conv_a", "running", 2)] });
  send({ type: "changed", items: [row("conv_b", "running", 2)] });
  vi.advanceTimersByTime(TASK_STATE_COALESCE_MS);
  expect(invalidate).toHaveBeenCalledTimes(1);

  send({ type: "changed", items: [row("conv_a", "idle", 3)] });
  vi.advanceTimersByTime(TASK_REREAD_MIN_GAP_MS - 1);
  expect(invalidate).toHaveBeenCalledTimes(1);
  vi.advanceTimersByTime(1);
  expect(invalidate).toHaveBeenCalledTimes(2);
});

it("re-reads when a worker the list shows idle is already running at first sight", () => {
  mount([task("a")]);
  send({ type: "snapshot", items: [row("conv_a", "running")] });
  vi.advanceTimersByTime(TASK_STATE_COALESCE_MS);
  expect(invalidate).toHaveBeenCalledTimes(1);
});

it("doesn't count a worker on an offline runner as running", () => {
  mount([task("a")]);
  send({ type: "snapshot", items: [row("conv_a", "running", 1, false)] });
  send({ type: "changed", items: [row("conv_a", "running", 2, false)] });
  vi.advanceTimersByTime(TASK_STEP_REFRESH_MS);
  expect(invalidate).not.toHaveBeenCalled();
});

it("re-reads a running worker's step at most once a window", () => {
  mount([task("a", { running: true, step: "Reading the code" })]);
  send({ type: "snapshot", items: [row("conv_a", "running", 1)] });
  expect(invalidate).not.toHaveBeenCalled();

  send({ type: "changed", items: [row("conv_a", "running", 2)] });
  send({ type: "changed", items: [row("conv_a", "running", 3)] });
  expect(invalidate).not.toHaveBeenCalled();
  vi.advanceTimersByTime(0);
  expect(invalidate).toHaveBeenCalledTimes(1);

  send({ type: "changed", items: [row("conv_a", "running", 4)] });
  vi.advanceTimersByTime(TASK_STEP_REFRESH_MS - 1);
  expect(invalidate).toHaveBeenCalledTimes(1);
  vi.advanceTimersByTime(1);
  expect(invalidate).toHaveBeenCalledTimes(2);
});
