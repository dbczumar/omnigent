import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach } from "vitest";
import * as goalsApi from "@/lib/goalsApi";
import {
  useAgentGoals,
  useCreateGoal,
  useDeleteGoal,
  useGlobalGoals,
  useUpdateGoal,
} from "./useGoals";

vi.mock("@/lib/goalsApi", async (importOriginal) => {
  const actual = await importOriginal<typeof goalsApi>();
  return {
    ...actual,
    listAgentGoals: vi.fn(),
    listGlobalGoals: vi.fn(),
    createGlobalGoal: vi.fn(),
    updateGoal: vi.fn(),
    deleteGoal: vi.fn(),
  };
});

const goal: goalsApi.Goal = {
  id: "g1",
  agent_id: "a1",
  title: "Ship",
  description: null,
  status: "active",
  priority: "normal",
  created_by: "user",
  created_at: 1,
  updated_at: 1,
  active_tasks: 1,
  done_tasks: 0,
  needs_you_count: 0,
  projects_count: 0,
};

function setup() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { client, wrapper };
}

beforeEach(() => {
  vi.mocked(goalsApi.listAgentGoals).mockReset();
  vi.mocked(goalsApi.listGlobalGoals).mockReset();
  vi.mocked(goalsApi.createGlobalGoal).mockReset();
  vi.mocked(goalsApi.updateGoal).mockReset();
  vi.mocked(goalsApi.deleteGoal).mockReset();
});

describe("useAgentGoals", () => {
  it("loads the agent's goals", async () => {
    vi.mocked(goalsApi.listAgentGoals).mockResolvedValue([goal]);
    const { wrapper } = setup();
    const { result } = renderHook(() => useAgentGoals("a1"), { wrapper });

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(result.current.data).toEqual([goal]);
    expect(goalsApi.listAgentGoals).toHaveBeenCalledWith("a1", expect.anything());
  });

  it("stays idle without an agent", () => {
    const { wrapper } = setup();
    const { result } = renderHook(() => useAgentGoals(null), { wrapper });
    expect(result.current.fetchStatus).toBe("idle");
    expect(goalsApi.listAgentGoals).not.toHaveBeenCalled();
  });
});

describe("useGlobalGoals", () => {
  it("passes the status filter through", async () => {
    vi.mocked(goalsApi.listGlobalGoals).mockResolvedValue([]);
    const { wrapper } = setup();
    const { result } = renderHook(() => useGlobalGoals({ status: "paused" }), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(goalsApi.listGlobalGoals).toHaveBeenCalledWith({ status: "paused" }, expect.anything());
  });

  it("refreshes within 2s while visible and pauses when the tab is hidden", async () => {
    vi.useFakeTimers();
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    try {
      vi.mocked(goalsApi.listGlobalGoals).mockResolvedValue([goal]);
      const { wrapper } = setup();
      renderHook(() => useGlobalGoals({ status: "active" }), { wrapper });
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(goalsApi.listGlobalGoals).toHaveBeenCalledTimes(1);

      await act(() => vi.advanceTimersByTimeAsync(2_000));
      expect(goalsApi.listGlobalGoals).toHaveBeenCalledTimes(2);

      visibility.mockReturnValue("hidden");
      await act(() => vi.advanceTimersByTimeAsync(10_000));
      expect(goalsApi.listGlobalGoals).toHaveBeenCalledTimes(2);
    } finally {
      visibility.mockRestore();
      vi.useRealTimers();
    }
  });
});

describe("goal mutations", () => {
  it("create refreshes goals and the global tasks list", async () => {
    vi.mocked(goalsApi.createGlobalGoal).mockResolvedValue(goal);
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, "invalidateQueries");
    const { result } = renderHook(() => useCreateGoal(), { wrapper });

    await act(async () => {
      await result.current.mutateAsync({ title: "Ship", agent_id: "a1" });
    });

    expect(goalsApi.createGlobalGoal).toHaveBeenCalledWith({ title: "Ship", agent_id: "a1" });
    expect(spy).toHaveBeenCalledWith({ queryKey: goalsApi.GOALS_QUERY_KEY });
    expect(spy).toHaveBeenCalledWith({ queryKey: ["global-tasks"] });
  });

  it("update sends the patch and refreshes", async () => {
    vi.mocked(goalsApi.updateGoal).mockResolvedValue({ ...goal, status: "paused" });
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, "invalidateQueries");
    const { result } = renderHook(() => useUpdateGoal(), { wrapper });

    await act(async () => {
      await result.current.mutateAsync({ goalId: "g1", patch: { status: "paused" } });
    });

    expect(goalsApi.updateGoal).toHaveBeenCalledWith("g1", { status: "paused" });
    expect(spy).toHaveBeenCalledWith({ queryKey: goalsApi.GOALS_QUERY_KEY });
  });

  it("delete removes the goal and refreshes", async () => {
    vi.mocked(goalsApi.deleteGoal).mockResolvedValue(undefined);
    const { client, wrapper } = setup();
    const spy = vi.spyOn(client, "invalidateQueries");
    const { result } = renderHook(() => useDeleteGoal(), { wrapper });

    await act(async () => {
      await result.current.mutateAsync("g1");
    });

    expect(goalsApi.deleteGoal).toHaveBeenCalledWith("g1");
    expect(spy).toHaveBeenCalledWith({ queryKey: ["global-tasks"] });
  });
});
