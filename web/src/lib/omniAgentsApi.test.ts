import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  agentDestination,
  claimOmniAgentThread,
  createOmniAgent,
  getOmniAgentThread,
  listOmniAgents,
  type OmniAgent,
} from "./omniAgentsApi";

function mockResponse(body: unknown, status = 200): Response {
  return {
    ok: status < 400,
    status,
    statusText: "",
    headers: new Headers(),
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

const fetchMock = vi.fn();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const agent = { id: "a1", name: "Research & notes" } as OmniAgent;

describe("omniAgentsApi", () => {
  it("lists agents from the data envelope", async () => {
    fetchMock.mockResolvedValueOnce(mockResponse({ object: "list", data: [agent] }));
    await expect(listOmniAgents()).resolves.toEqual([agent]);
    expect(String(fetchMock.mock.calls[0][0])).toContain("/v1/omni-agents");
  });

  it("creates an agent with a JSON body", async () => {
    fetchMock.mockResolvedValueOnce(mockResponse(agent));
    await createOmniAgent({ name: "Research & notes", instructions: "x" });
    const [, init] = fetchMock.mock.calls[0];
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ name: "Research & notes", instructions: "x" });
  });

  it("sends the harness and chat agent picked before the first message", async () => {
    fetchMock.mockResolvedValueOnce(mockResponse(agent));
    await createOmniAgent({
      chosen_name: "Reviewer",
      worker_harness: "codex-native",
      chat_agent_id: "ag_codex",
    });
    const [, init] = fetchMock.mock.calls[0];
    expect(JSON.parse(init.body)).toEqual({
      chosen_name: "Reviewer",
      worker_harness: "codex-native",
      chat_agent_id: "ag_codex",
    });
  });

  it("reads and claims the caller's thread", async () => {
    fetchMock.mockResolvedValueOnce(mockResponse({ agent_id: "a1", conversation_id: null }));
    await expect(getOmniAgentThread("a1")).resolves.toMatchObject({ conversation_id: null });
    fetchMock.mockResolvedValueOnce(
      mockResponse({ agent_id: "a1", conversation_id: "c0", claimed: false }),
    );
    await expect(claimOmniAgentThread("a1", "c9")).resolves.toMatchObject({
      conversation_id: "c0",
    });
    const [url, init] = fetchMock.mock.calls[1];
    expect(String(url)).toContain("/v1/omni-agents/a1/thread");
    expect(init.method).toBe("PUT");
    expect(JSON.parse(init.body)).toEqual({ conversation_id: "c9" });
  });

  it("sends the person's time zone when it opens or claims the thread", async () => {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    fetchMock.mockResolvedValue(mockResponse({ agent_id: "a1", conversation_id: "c0" }));
    await getOmniAgentThread("a1");
    await claimOmniAgentThread("a1", "c9");
    for (const [, init] of fetchMock.mock.calls) {
      expect(new Headers(init.headers).get("X-Omnigent-Timezone")).toBe(zone);
    }
  });

  it("surfaces server errors", async () => {
    fetchMock.mockResolvedValueOnce(mockResponse({ error: { message: "nope" } }, 404));
    await expect(getOmniAgentThread("missing")).rejects.toThrow();
  });
});

describe("agentDestination", () => {
  it("opens the thread when there is one", () => {
    expect(agentDestination(agent, "c1")).toBe("/c/c1");
  });

  it("starts a chat in the agent's project otherwise", () => {
    expect(agentDestination(agent, null)).toBe("/?project=Research%20%26%20notes");
  });
});
