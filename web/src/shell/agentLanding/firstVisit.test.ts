import { beforeEach, describe, expect, it, vi } from "vitest";

const fetchMock = vi.fn();
vi.mock("@/lib/identity", () => ({ authenticatedFetch: (url: string) => fetchMock(url) }));
const listOmniAgentsMock = vi.fn();
const getOmniAgentThreadMock = vi.fn();
vi.mock("@/lib/omniAgentsApi", () => ({
  listOmniAgents: () => listOmniAgentsMock(),
  getOmniAgentThread: (id: string) => getOmniAgentThreadMock(id),
}));

import { firstVisitDestination } from "./firstVisit";

const OMNI = { id: "agent_omni", name: "Omni", builtin: "omni" };

function sessions(data: unknown[]) {
  return { ok: true, json: async () => ({ data }) };
}

beforeEach(() => {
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
