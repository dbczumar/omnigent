import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type * as GlobalTasksApi from "@/lib/globalTasksApi";
import type * as OmniAgentsApi from "@/lib/omniAgentsApi";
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
// The list's other live hooks have their own tests; this one only reads the busy state.
vi.mock("@/hooks/useTaskWorkerUpdates", () => ({ useTaskWorkerUpdates: () => undefined }));
vi.mock("@/hooks/useTaskTicketUpdates", () => ({ useTaskTicketUpdates: () => undefined }));
vi.mock("@/lib/globalTasksApi", async (importOriginal) => ({
  ...(await importOriginal<typeof GlobalTasksApi>()),
  listTasks: vi.fn(async () => ({ data: [] })),
}));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApi>()),
  getOmniAgentsWorking: vi.fn(async () => ({ agents: [] })),
}));

const { TASK_FILED_COALESCE_MS, TASK_FILED_MAX_WAIT_MS, useTaskFiledUpdates } =
  await import("./useTaskFiledUpdates");
const { useTaskList } = await import("@/pages/globalTasks/TaskList");
const { useOmniAgentsWorking } = await import("./useOmniAgentsWorking");
const { OMNI_AGENTS_WORKING_QUERY_KEY } = await import("@/lib/omniAgentsApi");

function send(frame: SessionUpdatesFrame) {
  for (const listener of [...listeners]) listener(frame);
}

const FILED: SessionUpdatesFrame = { type: "tasks_changed", project_id: "p1", ticket_id: "t1" };

let client: QueryClient;
let invalidate: ReturnType<typeof vi.spyOn>;

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

beforeEach(() => {
  vi.useFakeTimers();
  listeners.clear();
  client = new QueryClient();
  invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

it("calls back once for a burst of filings and ignores other frames", () => {
  const onFiled = vi.fn();
  renderHook(() => useTaskFiledUpdates(onFiled), { wrapper });
  send(FILED);
  send(FILED);
  send({ type: "heartbeat" });
  send({ type: "projects_changed" });
  expect(onFiled).not.toHaveBeenCalled();
  vi.advanceTimersByTime(TASK_FILED_COALESCE_MS);
  expect(onFiled).toHaveBeenCalledTimes(1);
});

it("still re-reads during a steady stream of filings", () => {
  const onFiled = vi.fn();
  renderHook(() => useTaskFiledUpdates(onFiled), { wrapper });
  // A filing every 100 ms never leaves the quiet gap a burst waits for.
  for (let elapsed = 0; elapsed < TASK_FILED_MAX_WAIT_MS * 2; elapsed += 100) {
    send(FILED);
    vi.advanceTimersByTime(100);
  }
  expect(onFiled.mock.calls.length).toBeGreaterThanOrEqual(2);
});

it("stops listening once unmounted", () => {
  const onFiled = vi.fn();
  const { unmount } = renderHook(() => useTaskFiledUpdates(onFiled), { wrapper });
  unmount();
  send(FILED);
  vi.advanceTimersByTime(TASK_FILED_COALESCE_MS);
  expect(onFiled).not.toHaveBeenCalled();
  expect(listeners.size).toBe(0);
});

it("re-reads the Tasks list for its scope when a task is filed", () => {
  const scope = { doneDays: 0, project: "p1" } as const;
  renderHook(() => useTaskList(scope as never), { wrapper });
  send(FILED);
  vi.advanceTimersByTime(TASK_FILED_COALESCE_MS);
  expect(invalidate).toHaveBeenCalledWith(
    expect.objectContaining({ queryKey: expect.any(Array), exact: true }),
    { cancelRefetch: false },
  );
  const [filter] = invalidate.mock.calls[0];
  expect(filter.queryKey).toEqual(expect.arrayContaining(["global-tasks"]));
});

it("re-reads the sidebar's busy agents when a task is filed", () => {
  renderHook(() => useOmniAgentsWorking(), { wrapper });
  send(FILED);
  vi.advanceTimersByTime(TASK_FILED_COALESCE_MS);
  expect(invalidate).toHaveBeenCalledWith(
    { queryKey: OMNI_AGENTS_WORKING_QUERY_KEY, exact: true },
    { cancelRefetch: false },
  );
});
