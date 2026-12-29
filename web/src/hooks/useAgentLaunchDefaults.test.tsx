import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { authenticatedFetch } from "@/lib/identity";
import { useAgentLaunchDefaults } from "./useAgentLaunchDefaults";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn(), getCurrentUserId: () => "alice" }));
const fetchMock = vi.mocked(authenticatedFetch);

function answer(body: { model: string | null; effort: string | null }) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

function render() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderHook(() => useAgentLaunchDefaults("host_1", "claude-native", "proj_1"), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  fetchMock.mockReset();
});

describe("useAgentLaunchDefaults", () => {
  it("asks again while a cold host probe leaves the answer without a model", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fetchMock
      .mockResolvedValueOnce(answer({ model: null, effort: "medium" }))
      .mockResolvedValue(answer({ model: "claude-opus-5-6", effort: "medium" }));
    const { result } = render();
    await waitFor(() => expect(result.current.data).toEqual({ model: null, effort: "medium" }));
    expect(result.current.pending).toBe(false);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000);
    });
    await waitFor(() => expect(result.current.data?.model).toBe("claude-opus-5-6"));
    const calls = fetchMock.mock.calls.length;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(fetchMock.mock.calls.length).toBe(calls);
  });

  it("stops asking after about a minute when the host never lists a model", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    fetchMock.mockImplementation(async () => answer({ model: null, effort: "medium" }));
    render();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5 * 60_000);
    });
    const calls = fetchMock.mock.calls.length;
    expect(calls).toBeGreaterThan(5);
    expect(calls).toBeLessThanOrEqual(14);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5 * 60_000);
    });
    expect(fetchMock.mock.calls.length).toBe(calls);
  });
});
