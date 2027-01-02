import type { ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as needsYouApi from "@/lib/needsYouApi";
import { NEEDS_YOU_REFETCH_MS, useNeedsYouFeed } from "./useNeedsYou";

vi.mock("@/hooks/useTaskFiledUpdates", () => ({
  useTaskFiledUpdates: vi.fn(),
}));

vi.mock("@/lib/needsYouApi", async (importOriginal) => {
  const actual = await importOriginal<typeof needsYouApi>();
  return {
    ...actual,
    getNeedsYouFeed: vi.fn(),
  };
});

const EMPTY_FEED: needsYouApi.NeedsYouFeed = {
  items: [],
  systemic_banners: [],
  open_count: 0,
};

function makeWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

beforeEach(() => {
  vi.mocked(needsYouApi.getNeedsYouFeed).mockReset().mockResolvedValue(EMPTY_FEED);
});

afterEach(() => {
  vi.useRealTimers();
});

describe("useNeedsYouFeed", () => {
  it("refreshes within 2s while visible and pauses when the tab is hidden", async () => {
    vi.useFakeTimers();
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    try {
      expect(NEEDS_YOU_REFETCH_MS).toBeLessThanOrEqual(2_000);
      renderHook(() => useNeedsYouFeed(true), { wrapper: makeWrapper() });
      await act(() => vi.advanceTimersByTimeAsync(0));
      expect(needsYouApi.getNeedsYouFeed).toHaveBeenCalledTimes(1);

      await act(() => vi.advanceTimersByTimeAsync(NEEDS_YOU_REFETCH_MS));
      expect(needsYouApi.getNeedsYouFeed).toHaveBeenCalledTimes(2);

      visibility.mockReturnValue("hidden");
      await act(() => vi.advanceTimersByTimeAsync(10_000));
      expect(needsYouApi.getNeedsYouFeed).toHaveBeenCalledTimes(2);
    } finally {
      visibility.mockRestore();
    }
  });

  it("stays idle when disabled", async () => {
    vi.useFakeTimers();
    renderHook(() => useNeedsYouFeed(false), { wrapper: makeWrapper() });
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(needsYouApi.getNeedsYouFeed).not.toHaveBeenCalled();
  });

  it("refetches on remount even when cached data is still fresh", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 60_000 } },
    });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );

    const first = renderHook(() => useNeedsYouFeed(true), { wrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(needsYouApi.getNeedsYouFeed).toHaveBeenCalledTimes(1);

    first.unmount();

    renderHook(() => useNeedsYouFeed(true), { wrapper });
    await act(async () => {
      await Promise.resolve();
    });
    expect(needsYouApi.getNeedsYouFeed).toHaveBeenCalledTimes(2);
  });
});
