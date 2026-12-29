import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type * as globalTasksApi from "@/lib/globalTasksApi";
import type * as urgentNotices from "@/lib/urgentNotices";
import { globalTaskKeys, listGlobalTasks, type GlobalTask } from "@/lib/globalTasksApi";
import { showUrgentNotice } from "@/lib/urgentNotices";
import { URGENT_REFETCH_MS, useNeedsYouCount, useUrgentNotices } from "./useNeedsYouCount";

vi.mock("@/lib/globalTasksApi", async (importOriginal) => ({
  ...(await importOriginal<typeof globalTasksApi>()),
  listGlobalTasks: vi.fn(),
}));
// The notice itself is covered in urgentNotices.test.ts; here, only when one is raised.
vi.mock("@/lib/urgentNotices", async (importOriginal) => ({
  ...(await importOriginal<typeof urgentNotices>()),
  showUrgentNotice: vi.fn(),
}));

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);
const task = (id: string, needsYou: boolean) => ({ id, needs_you: needsYou }) as GlobalTask;
const list = (...data: GlobalTask[]) => ({ data, projects: [], truncated: false });

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.mocked(listGlobalTasks).mockReset();
});
afterEach(() => {
  cleanup();
  client.clear();
});

it("counts the tasks that need the viewer and drops one once its ask is answered", async () => {
  vi.mocked(listGlobalTasks).mockResolvedValue(
    list(task("a", true), task("b", false), task("c", true)),
  );
  const { result } = renderHook(() => useNeedsYouCount(true), { wrapper });
  await waitFor(() => expect(result.current).toBe(2));
  expect(listGlobalTasks).toHaveBeenCalledWith("mine", 7, expect.anything());

  vi.mocked(listGlobalTasks).mockResolvedValue(
    list(task("a", false), task("b", false), task("c", true)),
  );
  // What answering an ask on the Tasks page does.
  await act(() => client.invalidateQueries({ queryKey: globalTaskKeys.all }));
  await waitFor(() => expect(result.current).toBe(1));
});

it("reads nothing when the Tasks page is off", () => {
  const { result } = renderHook(() => useNeedsYouCount(false), { wrapper });
  expect(result.current).toBe(0);
  expect(listGlobalTasks).not.toHaveBeenCalled();
});

describe("useUrgentNotices", () => {
  const routed = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
  const urgentAsk = {
    ...task("u", true),
    title: "Checkout is down",
    state: "in_progress",
    priority: "urgent",
    updated_at: Math.floor(Date.now() / 1000),
    ask: { reason: "question", question: "Roll back?", position: 4 },
  } as GlobalTask;

  beforeEach(() => {
    window.localStorage.clear();
    vi.mocked(showUrgentNotice).mockReset();
  });

  it("raises one notice per Urgent question, however often the list refreshes", async () => {
    vi.mocked(listGlobalTasks).mockResolvedValue(
      list(urgentAsk, { ...urgentAsk, id: "h", priority: "high" } as GlobalTask),
    );
    renderHook(() => useUrgentNotices(true), { wrapper: routed });
    await waitFor(() => expect(showUrgentNotice).toHaveBeenCalledTimes(1));
    expect(vi.mocked(showUrgentNotice).mock.calls[0][0].id).toBe("u");

    await act(() => client.invalidateQueries({ queryKey: globalTaskKeys.all }));
    await waitFor(() => expect(listGlobalTasks).toHaveBeenCalledTimes(2));
    expect(showUrgentNotice).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["moving", 0, URGENT_REFETCH_MS],
    ["quiet for an hour", 3600, 30_000],
  ])("reads Urgent work that's %s at its pace", async (_name, idleSeconds, expected) => {
    const updated = urgentAsk.updated_at - idleSeconds;
    vi.mocked(listGlobalTasks).mockResolvedValue(list({ ...urgentAsk, updated_at: updated }));
    renderHook(() => useNeedsYouCount(true), { wrapper });
    await waitFor(() => expect(listGlobalTasks).toHaveBeenCalledTimes(1));
    const query = client.getQueryCache().find({ queryKey: globalTaskKeys.list("mine", 7) });
    await waitFor(() => expect(query?.state.data).toBeTruthy());
    const interval = query?.observers[0]?.options.refetchInterval;
    expect(typeof interval === "function" ? interval(query as never) : interval).toBe(expected);
  });
});
