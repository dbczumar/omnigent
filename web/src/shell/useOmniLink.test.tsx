import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, expect, it, vi } from "vitest";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { useOmniLink } from "./useOmniLink";

const api = vi.hoisted(() => ({
  listOmniAgents: vi.fn(),
  getOmniAgentThread: vi.fn(),
}));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...api,
}));

const omni = {
  object: "omni_agent",
  id: "omni-id",
  project_id: "omni-id",
  name: "Omni",
  description: "",
  instructions: "",
  builtin: "omni",
  owner: null,
  icon: "starfish",
  worker_harness: null,
  created_at: 0,
  updated_at: 0,
} satisfies OmniAgent;

function renderLink() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(() => useOmniLink(), { wrapper });
}

beforeEach(() => {
  for (const fn of Object.values(api)) fn.mockReset();
});

it("points at the viewer's Omni thread once it's known", async () => {
  api.listOmniAgents.mockResolvedValue([omni]);
  api.getOmniAgentThread.mockResolvedValue({ agent_id: omni.id, conversation_id: "conv 1" });
  const { result } = renderLink();
  await waitFor(() => expect(result.current?.to).toBe("/c/conv%201"));
  expect(api.getOmniAgentThread).toHaveBeenCalledWith("omni-id");
});

it("starts a chat in Omni's project before a thread exists", async () => {
  api.listOmniAgents.mockResolvedValue([omni]);
  api.getOmniAgentThread.mockResolvedValue({ agent_id: omni.id, conversation_id: null });
  const { result } = renderLink();
  await waitFor(() => expect(result.current?.to).toBe("/?project=Omni"));
});

it("is null when Omni isn't listed, so the logo keeps its old destination", async () => {
  api.listOmniAgents.mockResolvedValue([{ ...omni, id: "mine", builtin: null }]);
  const { result } = renderLink();
  await waitFor(() => expect(api.listOmniAgents).toHaveBeenCalled());
  expect(result.current).toBeNull();
  expect(api.getOmniAgentThread).not.toHaveBeenCalled();
});

it("re-reads the thread on resolve, so a thread made since the href was cached opens", async () => {
  api.listOmniAgents.mockResolvedValue([omni]);
  api.getOmniAgentThread.mockResolvedValueOnce({ agent_id: omni.id, conversation_id: null });
  const { result } = renderLink();
  await waitFor(() => expect(result.current?.to).toBe("/?project=Omni"));
  api.getOmniAgentThread.mockResolvedValue({ agent_id: omni.id, conversation_id: "conv_new" });
  await expect(result.current!.resolve()).resolves.toBe("/c/conv_new");
  await waitFor(() => expect(result.current?.to).toBe("/c/conv_new"));
});

it("resolves to a new chat in Omni's project when the thread read fails", async () => {
  api.listOmniAgents.mockResolvedValue([omni]);
  api.getOmniAgentThread.mockRejectedValue(new Error("boom"));
  const { result } = renderLink();
  await waitFor(() => expect(result.current).not.toBeNull());
  await expect(result.current!.resolve()).resolves.toBe("/?project=Omni");
});
