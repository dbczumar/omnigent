import { beforeEach, describe, expect, it, vi } from "vitest";

const fetchMock = vi.fn();
vi.mock("@/lib/identity", () => ({ authenticatedFetch: (url: string) => fetchMock(url) }));
const listOmniAgentsMock = vi.fn();
const getOmniAgentThreadMock = vi.fn();
vi.mock("@/lib/omniAgentsApi", () => ({
  listOmniAgents: () => listOmniAgentsMock(),
  getOmniAgentThread: (id: string) => getOmniAgentThreadMock(id),
}));

const navigateMock = vi.fn();
vi.mock("@/lib/routing", () => ({ useNavigate: () => navigateMock }));

import { createElement, StrictMode, type ReactNode } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import {
  FIRST_VISIT_DONE_STORAGE_KEY,
  firstVisitDestination,
  resetFirstVisitCheckForTests,
  useFirstVisitRedirect,
} from "./firstVisit";

const OMNI = { id: "agent_omni", name: "Omni", builtin: "omni" };

function sessions(data: unknown[]) {
  return { ok: true, json: async () => ({ data }) };
}

beforeEach(() => {
  resetFirstVisitCheckForTests();
  window.localStorage.clear();
  navigateMock.mockReset();
  fetchMock.mockReset();
  listOmniAgentsMock.mockReset().mockResolvedValue([OMNI]);
  getOmniAgentThreadMock.mockReset();
});

describe("firstVisitDestination", () => {
  it("stays home for someone who already has a session", async () => {
    fetchMock.mockResolvedValue(sessions([{ id: "conv_1" }]));
    await expect(firstVisitDestination()).resolves.toBeNull();
    expect(fetchMock).toHaveBeenCalledWith("/v1/sessions?limit=1&visibility=mine");
    expect(listOmniAgentsMock).not.toHaveBeenCalled();
  });

  it("opens Omni's thread when there is one", async () => {
    fetchMock.mockResolvedValue(sessions([]));
    getOmniAgentThreadMock.mockResolvedValue({ agent_id: OMNI.id, conversation_id: "conv_omni" });
    await expect(firstVisitDestination()).resolves.toBe("/c/conv_omni");
    expect(getOmniAgentThreadMock).toHaveBeenCalledWith(OMNI.id);
  });

  it("opens the composer in Omni's project before the thread exists", async () => {
    fetchMock.mockResolvedValue(sessions([]));
    getOmniAgentThreadMock.mockResolvedValue({ agent_id: OMNI.id, conversation_id: null });
    await expect(firstVisitDestination()).resolves.toBe("/?project=Omni");
  });

  it("stays home when the session list can't be read", async () => {
    fetchMock.mockResolvedValue({ ok: false, json: async () => ({}) });
    await expect(firstVisitDestination()).resolves.toBeNull();
  });
});

describe("useFirstVisitRedirect", () => {
  it("stays on the plain home page once this browser marked the first visit done", async () => {
    window.localStorage.setItem(FIRST_VISIT_DONE_STORAGE_KEY, "1");
    fetchMock.mockResolvedValue(sessions([]));
    getOmniAgentThreadMock.mockResolvedValue({ agent_id: OMNI.id, conversation_id: null });
    const client = new QueryClient();
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children);
    renderHook(() => useFirstVisitRedirect(true), { wrapper });
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(navigateMock).not.toHaveBeenCalled();
  });

  it("refreshes the project list before going to Omni", async () => {
    fetchMock.mockResolvedValue(sessions([]));
    getOmniAgentThreadMock.mockResolvedValue({ agent_id: OMNI.id, conversation_id: null });
    const client = new QueryClient();
    // A project list cached before Omni's project existed.
    client.setQueryData(["projects"], []);
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client }, children);
    renderHook(() => useFirstVisitRedirect(true), { wrapper });
    await waitFor(() =>
      expect(navigateMock).toHaveBeenCalledWith("/?project=Omni", { replace: true }),
    );
    expect(client.getQueryState(["projects"])?.isInvalidated).toBe(true);
  });

  it("checks once per page load", async () => {
    fetchMock.mockResolvedValue(sessions([{ id: "conv_1" }]));
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: new QueryClient() }, children);
    renderHook(() => useFirstVisitRedirect(true), { wrapper });
    renderHook(() => useFirstVisitRedirect(true), { wrapper });
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    expect(navigateMock).not.toHaveBeenCalled();
  });

  it("stays put when the person leaves the page before the check finishes", async () => {
    let answer!: (value: unknown) => void;
    fetchMock.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    getOmniAgentThreadMock.mockResolvedValue({ agent_id: OMNI.id, conversation_id: "conv_omni" });
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: new QueryClient() }, children);
    const { unmount } = renderHook(() => useFirstVisitRedirect(true), { wrapper });
    unmount();
    answer(sessions([]));
    await waitFor(() => expect(getOmniAgentThreadMock).toHaveBeenCalled());
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });
    expect(navigateMock).not.toHaveBeenCalled();
  });

  it("still goes to Omni when the home page remounts while the check is in flight", async () => {
    let answer!: (value: unknown) => void;
    fetchMock.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    getOmniAgentThreadMock.mockResolvedValue({ agent_id: OMNI.id, conversation_id: "conv_omni" });
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: new QueryClient() }, children);
    const first = renderHook(() => useFirstVisitRedirect(true), { wrapper });
    first.unmount();
    renderHook(() => useFirstVisitRedirect(true), { wrapper });
    answer(sessions([]));
    await waitFor(() =>
      expect(navigateMock).toHaveBeenCalledWith("/c/conv_omni", { replace: true }),
    );
    expect(navigateMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("goes to Omni once under StrictMode's replayed effects", async () => {
    fetchMock.mockResolvedValue(sessions([]));
    getOmniAgentThreadMock.mockResolvedValue({ agent_id: OMNI.id, conversation_id: null });
    const client = new QueryClient();
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(StrictMode, null, createElement(QueryClientProvider, { client }, children));
    renderHook(() => useFirstVisitRedirect(true), { wrapper });
    await waitFor(() =>
      expect(navigateMock).toHaveBeenCalledWith("/?project=Omni", { replace: true }),
    );
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });
    expect(navigateMock).toHaveBeenCalledTimes(1);
  });

  it("stays put once the person has typed into the home page's address", async () => {
    let answer!: (value: unknown) => void;
    fetchMock.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    getOmniAgentThreadMock.mockResolvedValue({ agent_id: OMNI.id, conversation_id: "conv_omni" });
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(QueryClientProvider, { client: new QueryClient() }, children);
    const { rerender } = renderHook(({ bare }) => useFirstVisitRedirect(bare), {
      wrapper,
      initialProps: { bare: true },
    });
    rerender({ bare: false });
    answer(sessions([]));
    await waitFor(() => expect(getOmniAgentThreadMock).toHaveBeenCalled());
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });
    // Back on the bare home page later, the answer they didn't wait for is stale.
    rerender({ bare: true });
    await new Promise((resolve) => {
      setTimeout(resolve, 0);
    });
    expect(navigateMock).not.toHaveBeenCalled();
  });
});
