import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type * as globalTasksApi from "@/lib/globalTasksApi";
import { globalTaskKeys, listGlobalTasks, type GlobalTask } from "@/lib/globalTasksApi";
import { useNeedsYouCount } from "./useNeedsYouCount";

vi.mock("@/lib/globalTasksApi", async (importOriginal) => ({
  ...(await importOriginal<typeof globalTasksApi>()),
  listGlobalTasks: vi.fn(),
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
