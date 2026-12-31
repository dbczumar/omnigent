import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type * as IdentityModule from "@/lib/identity";
import type * as OmniAgentsApiModule from "@/lib/omniAgentsApi";
import { WARM_START_MAX_AGE_MS, type WarmLaunch, useWarmNewAgent } from "./useWarmNewAgent";

// The server calls are stubbed so each test can count them: these tests are about which
// agents the hook starts and discards, not the requests' wire format.
const api = vi.hoisted(() => ({
  createOmniAgent: vi.fn(),
  discardWarmOmniAgent: vi.fn(),
  authenticatedFetch: vi.fn(),
}));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApiModule>()),
  createOmniAgent: api.createOmniAgent,
  discardWarmOmniAgent: api.discardWarmOmniAgent,
}));
vi.mock("@/lib/identity", async (importOriginal) => ({
  ...(await importOriginal<typeof IdentityModule>()),
  authenticatedFetch: api.authenticatedFetch,
}));

const LAUNCH: WarmLaunch = {
  hostId: "host-1",
  agentId: "claude-native-ui",
  labels: { "omnigent.ui": "terminal" },
  terminalLaunchArgs: ["--permission-mode", "auto"],
};

let agents = 0;

beforeEach(() => {
  agents = 0;
  api.createOmniAgent.mockImplementation(async () => ({ id: `agent-${++agents}` }));
  api.discardWarmOmniAgent.mockResolvedValue(undefined);
  api.authenticatedFetch.mockImplementation(
    async () => new Response(JSON.stringify({ id: `session-${agents}` }), { status: 200 }),
  );
});

afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
});

async function settle() {
  await act(async () => {
    for (let i = 0; i < 5; i += 1) {
      // oxlint-disable-next-line no-await-in-loop -- each turn lets one more step of the start run
      await Promise.resolve();
    }
  });
}

describe("useWarmNewAgent", () => {
  it("saves the harness and chat agent the new agent was warmed on", async () => {
    const { result } = renderHook(() => useWarmNewAgent());
    const launch = { ...LAUNCH, workerHarness: "claude-native" };
    act(() => result.current.warm(launch));
    await settle();

    expect(api.createOmniAgent).toHaveBeenCalledWith({
      worker_harness: "claude-native",
      chat_agent_id: "claude-native-ui",
      warm: true,
    });
    await expect(result.current.take(launch)).resolves.toMatchObject({ agentId: "agent-1" });
  });

  it("saves the model and effort the new agent was warmed on", async () => {
    const { result } = renderHook(() => useWarmNewAgent());
    const launch = { ...LAUNCH, model: "opus", effort: "medium", modelChosen: true };
    act(() => result.current.warm(launch));
    await settle();

    expect(api.createOmniAgent).toHaveBeenCalledWith({
      model: "opus",
      effort: "medium",
      warm: true,
    });
    await expect(result.current.take(launch)).resolves.toMatchObject({ agentId: "agent-1" });
  });

  it("leaves a model the person didn't choose off the agent", async () => {
    const { result } = renderHook(() => useWarmNewAgent());
    const launch = { ...LAUNCH, model: "sonnet", effort: "low" };
    act(() => result.current.warm(launch));
    await settle();

    expect(api.createOmniAgent).toHaveBeenCalledWith({ warm: true });
    await expect(result.current.take(launch)).resolves.toMatchObject({ agentId: "agent-1" });
  });

  it("starts one agent and session per launch, and a send with it takes them", async () => {
    const { result } = renderHook(() => useWarmNewAgent());
    act(() => result.current.warm(LAUNCH));
    act(() => result.current.warm({ ...LAUNCH }));
    await settle();

    expect(api.createOmniAgent).toHaveBeenCalledTimes(1);
    expect(api.createOmniAgent).toHaveBeenCalledWith({ warm: true });
    const body = JSON.parse(api.authenticatedFetch.mock.calls[0][1].body as string);
    expect(body).toMatchObject({
      project_id: "agent-1",
      agent_id: "claude-native-ui",
      host_id: "host-1",
      labels: { "omnigent.ui": "terminal", omni_agent_thread: "agent-1" },
      terminal_launch_args: ["--permission-mode", "auto"],
    });

    await expect(result.current.take(LAUNCH)).resolves.toEqual({
      agentId: "agent-1",
      sessionId: "session-1",
    });
    expect(api.discardWarmOmniAgent).not.toHaveBeenCalled();
  });

  it("starts cold and discards the warm start when the send's settings differ", async () => {
    const { result } = renderHook(() => useWarmNewAgent());
    act(() => result.current.warm(LAUNCH));
    await settle();

    await expect(result.current.take({ ...LAUNCH, model: "other" })).resolves.toBeNull();
    await settle();
    expect(api.discardWarmOmniAgent).toHaveBeenCalledWith("agent-1", {});
  });

  it("swaps the warm start when settings change, a few times per page at most", async () => {
    const { result } = renderHook(() => useWarmNewAgent());
    for (const model of ["a", "b", "c", "d"]) {
      act(() => result.current.warm({ ...LAUNCH, model }));
      // oxlint-disable-next-line no-await-in-loop -- each swap must finish before the next
      await settle();
    }

    expect(api.createOmniAgent).toHaveBeenCalledTimes(3);
    expect(api.discardWarmOmniAgent.mock.calls.map(([id]) => id)).toEqual(["agent-1", "agent-2"]);
  });

  it("discards an unsent warm start after five minutes", async () => {
    vi.useFakeTimers();
    const { result } = renderHook(() => useWarmNewAgent());
    act(() => result.current.warm(LAUNCH));
    await settle();

    act(() => vi.advanceTimersByTime(WARM_START_MAX_AGE_MS));
    await settle();

    expect(api.discardWarmOmniAgent).toHaveBeenCalledWith("agent-1", {});
    await expect(result.current.take(LAUNCH)).resolves.toBeNull();
  });

  it("waits for a session still being created before discarding its agent", async () => {
    let finishCreate: (response: Response) => void = () => {};
    api.authenticatedFetch.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          finishCreate = resolve;
        }),
    );
    const { result, unmount } = renderHook(() => useWarmNewAgent());
    act(() => result.current.warm(LAUNCH));
    await settle();

    act(() => result.current.warm({ ...LAUNCH, model: "other" }));
    await settle();
    expect(api.discardWarmOmniAgent).not.toHaveBeenCalledWith("agent-1", {});

    finishCreate(new Response(JSON.stringify({ id: "session-1" }), { status: 200 }));
    await settle();
    expect(api.discardWarmOmniAgent).toHaveBeenCalledWith("agent-1", {});
    unmount();
  });

  it("discards it, outliving the page, when the page is left", async () => {
    const { result, unmount } = renderHook(() => useWarmNewAgent());
    act(() => result.current.warm(LAUNCH));
    await settle();

    act(() => window.dispatchEvent(new Event("pagehide")));
    expect(api.discardWarmOmniAgent).toHaveBeenCalledWith("agent-1", { keepalive: true });
    unmount();
    expect(api.discardWarmOmniAgent).toHaveBeenCalledTimes(1);
  });

  it("leaves a taken warm start alone when the page goes on to its chat", async () => {
    const { result, unmount } = renderHook(() => useWarmNewAgent());
    act(() => result.current.warm(LAUNCH));
    await settle();
    await result.current.take(LAUNCH);

    unmount();

    expect(api.discardWarmOmniAgent).not.toHaveBeenCalled();
  });

  it("discards an agent whose session failed to start, and sends cold", async () => {
    api.authenticatedFetch.mockResolvedValue(new Response("no", { status: 500 }));
    const { result } = renderHook(() => useWarmNewAgent());
    act(() => result.current.warm(LAUNCH));
    await settle();

    await expect(result.current.take(LAUNCH)).resolves.toBeNull();
    expect(api.discardWarmOmniAgent.mock.calls).toEqual([["agent-1"]]);
  });
});
