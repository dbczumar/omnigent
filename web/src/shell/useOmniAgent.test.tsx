import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import type * as OmniAgentsApiModule from "@/lib/omniAgentsApi";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import {
  UNNAMED_AGENT_REFETCH_MS,
  UNNAMED_AGENT_REFETCH_WINDOW_S,
  useOmniAgent,
} from "./AgentChatTitle";

const list = vi.hoisted(() => vi.fn());

vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApiModule>()),
  listOmniAgents: list,
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  list.mockReset();
});

function agent(overrides: Partial<OmniAgent>): OmniAgent {
  const created_at = Date.now() / 1000;
  return { id: "a1", name: "New agent", icon: "pip", created_at, ...overrides } as OmniAgent;
}

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

async function flush(ms = 0) {
  // React Query hands results over on its own timer tick.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms + 10);
  });
}

it("shows a new agent's chosen name without waiting for a push", async () => {
  vi.useFakeTimers();
  list
    .mockResolvedValueOnce([agent({ unnamed: true })])
    .mockResolvedValue([agent({ name: "Issue Labeler", unnamed: false })]);
  const { result } = renderHook(() => useOmniAgent("a1"), { wrapper });
  await flush();
  expect(result.current?.name).toBe("New agent");
  await flush(UNNAMED_AGENT_REFETCH_MS);
  expect(result.current?.name).toBe("Issue Labeler");
  // Once named, it goes back to refreshing only on pushes and focus.
  const calls = list.mock.calls.length;
  await flush(UNNAMED_AGENT_REFETCH_MS * 5);
  expect(list.mock.calls.length).toBe(calls);
});

it("doesn't poll for an agent that already has its name", async () => {
  vi.useFakeTimers();
  list.mockResolvedValue([agent({ name: "Trip agent" }), agent({ id: "a2", unnamed: true })]);
  renderHook(() => useOmniAgent("a1"), { wrapper });
  await flush();
  await flush(UNNAMED_AGENT_REFETCH_MS * 5);
  expect(list).toHaveBeenCalledTimes(1);
});

it("stops waiting for a name that never comes", async () => {
  vi.useFakeTimers();
  list.mockResolvedValue([agent({ unnamed: true })]);
  renderHook(() => useOmniAgent("a1"), { wrapper });
  await flush();
  await flush(UNNAMED_AGENT_REFETCH_WINDOW_S * 1000);
  const calls = list.mock.calls.length;
  await flush(UNNAMED_AGENT_REFETCH_MS * 5);
  expect(list.mock.calls.length).toBe(calls);
});
