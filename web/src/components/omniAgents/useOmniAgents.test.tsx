import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as OmniAgentsApi from "@/lib/omniAgentsApi";
import {
  OMNI_AGENT_TASK_CHAT_LABEL,
  OMNI_AGENT_THREAD_LABEL,
  OMNI_AGENTS_QUERY_KEY,
  type OmniAgent,
} from "@/lib/omniAgentsApi";

import {
  OMNI_AGENTS_LIVE_REFETCH_MS,
  OMNI_AGENTS_STALE_TIME_MS,
  omniAgentsQueryOptions,
  useOmniAgent,
  useOmniAgentOfChat,
  useOmniAgentSidebarFilter,
} from "./useOmniAgents";

const apiMocks = vi.hoisted(() => ({
  listOmniAgents: vi.fn(),
  listDeletedOmniAgents: vi.fn(),
}));

vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApi>()),
  listOmniAgents: apiMocks.listOmniAgents,
  listDeletedOmniAgents: apiMocks.listDeletedOmniAgents,
}));

function makeAgent(overrides: Partial<OmniAgent> = {}): OmniAgent {
  return {
    object: "omni_agent",
    id: "agent-1",
    project_id: "proj-agent-1",
    name: "Omni",
    description: "",
    instructions: "",
    builtin: "omni",
    owner: "user-1",
    icon: "starfish",
    worker_harness: null,
    created_at: 1000,
    updated_at: 1000,
    ...overrides,
  };
}

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

beforeEach(() => {
  apiMocks.listOmniAgents.mockReset().mockResolvedValue([makeAgent()]);
  apiMocks.listDeletedOmniAgents
    .mockReset()
    .mockResolvedValue([makeAgent({ id: "agent-gone", project_id: "proj-gone" })]);
});

describe("omniAgentsQueryOptions", () => {
  it("shares one key and freshness window, polling only when live", () => {
    const plain = omniAgentsQueryOptions();
    const live = omniAgentsQueryOptions({ live: true, enabled: false });
    expect(plain.queryKey).toEqual(OMNI_AGENTS_QUERY_KEY);
    expect(live.queryKey).toEqual(OMNI_AGENTS_QUERY_KEY);
    expect(plain.staleTime).toBe(OMNI_AGENTS_STALE_TIME_MS);
    expect(live.staleTime).toBe(OMNI_AGENTS_STALE_TIME_MS);
    expect(plain.enabled).toBe(true);
    expect(live.enabled).toBe(false);
    expect(plain.refetchInterval).toBeUndefined();
    expect(live.refetchInterval).toBe(OMNI_AGENTS_LIVE_REFETCH_MS);
  });
});

describe("useOmniAgent", () => {
  it("finds the agent by id", async () => {
    const { result } = renderHook(() => useOmniAgent("agent-1"), { wrapper: wrapper() });
    await waitFor(() => expect(result.current?.id).toBe("agent-1"));
  });

  it("does not fetch without an id", () => {
    const { result } = renderHook(() => useOmniAgent(null), { wrapper: wrapper() });
    expect(result.current).toBeNull();
    expect(apiMocks.listOmniAgents).not.toHaveBeenCalled();
  });
});

describe("useOmniAgentOfChat", () => {
  it("resolves an agent thread's agent", async () => {
    const chat = { labels: { [OMNI_AGENT_THREAD_LABEL]: "agent-1" }, project_id: "proj-agent-1" };
    const { result } = renderHook(() => useOmniAgentOfChat(chat, true), { wrapper: wrapper() });
    await waitFor(() => expect(result.current?.id).toBe("agent-1"));
  });

  it("stays null for an ordinary session or when disabled", () => {
    const agentChat = { labels: { [OMNI_AGENT_THREAD_LABEL]: "agent-1" }, project_id: null };
    const ordinary = renderHook(() => useOmniAgentOfChat({ labels: {}, project_id: "p" }, true), {
      wrapper: wrapper(),
    });
    const disabled = renderHook(() => useOmniAgentOfChat(agentChat, false), {
      wrapper: wrapper(),
    });
    expect(ordinary.result.current).toBeNull();
    expect(disabled.result.current).toBeNull();
    expect(apiMocks.listOmniAgents).not.toHaveBeenCalled();
  });
});

describe("useOmniAgentSidebarFilter", () => {
  const rawProjects = [
    { id: "proj-agent-1" },
    { id: "proj-gone" },
    { id: "proj-plain" },
    { id: null },
  ];

  it("hides live and deleted agents' projects and sessions", async () => {
    const { result } = renderHook(() => useOmniAgentSidebarFilter(rawProjects, true), {
      wrapper: wrapper(),
    });
    await waitFor(() =>
      expect(result.current.projects.map((project) => project.id)).toEqual(["proj-plain", null]),
    );
    const { isOmniAgentConversation } = result.current;
    expect(isOmniAgentConversation({ project_id: "proj-agent-1" })).toBe(true);
    expect(isOmniAgentConversation({ project_id: "proj-gone" })).toBe(true);
    expect(isOmniAgentConversation({ project_id: "proj-plain" })).toBe(false);
    expect(isOmniAgentConversation({ project_id: null })).toBe(false);
    // A task chat is the agent's even before the list loads its project.
    expect(
      isOmniAgentConversation({
        labels: { [OMNI_AGENT_TASK_CHAT_LABEL]: "ticket-1" },
        project_id: "proj-unknown",
      }),
    ).toBe(true);
  });

  it("passes projects through untouched when disabled", () => {
    const { result } = renderHook(() => useOmniAgentSidebarFilter(rawProjects, false), {
      wrapper: wrapper(),
    });
    expect(result.current.projects).toBe(rawProjects);
    expect(apiMocks.listOmniAgents).not.toHaveBeenCalled();
    expect(apiMocks.listDeletedOmniAgents).not.toHaveBeenCalled();
  });
});
