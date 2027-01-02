import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type * as GlobalTasksApi from "@/lib/globalTasksApi";

import { useTaskList } from "./TaskList";

const listTasksMock = vi.fn();

vi.mock("@/lib/globalTasksApi", async () => {
  const actual = await vi.importActual<typeof GlobalTasksApi>("@/lib/globalTasksApi");
  return {
    ...actual,
    listTasks: (...args: unknown[]) => listTasksMock(...args),
  };
});

vi.mock("@/hooks/useTaskWorkerUpdates", () => ({
  useTaskWorkerUpdates: () => {},
}));

vi.mock("@/hooks/useTaskFiledUpdates", () => ({
  useTaskFiledUpdates: () => {},
}));

describe("useTaskList", () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("refetches on remount even when cached data is still fresh", async () => {
    listTasksMock
      .mockResolvedValueOnce({ data: [], partial: false })
      .mockResolvedValueOnce({ data: [], partial: false });

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 60_000 } },
    });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const scope = { doneDays: 7, show: "mine" as const };
    const first = renderHook(() => useTaskList(scope), { wrapper });
    await waitFor(() => expect(first.result.current.isSuccess).toBe(true));
    expect(listTasksMock).toHaveBeenCalledTimes(1);
    first.unmount();

    const second = renderHook(() => useTaskList(scope), { wrapper });
    await waitFor(() => expect(listTasksMock).toHaveBeenCalledTimes(2));
    second.unmount();
  });
});
