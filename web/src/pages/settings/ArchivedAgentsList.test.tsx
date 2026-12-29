import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type * as RoutingModule from "@/lib/routing";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { ArchivedAgentsList } from "./ArchivedAgentsList";

const navigate = vi.fn();
vi.mock("@/lib/routing", async (importOriginal) => {
  const actual = await importOriginal<typeof RoutingModule>();
  return { ...actual, useNavigate: () => navigate };
});

const api = vi.hoisted(() => ({
  listDeletedOmniAgents: vi.fn(),
  restoreOmniAgent: vi.fn(),
  purgeOmniAgent: vi.fn(),
  getOmniAgentThread: vi.fn(),
}));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...api,
}));

const DAY = 86400;

function agent(id: string, extra: Partial<OmniAgent> = {}): OmniAgent {
  return {
    object: "omni_agent",
    id,
    project_id: id,
    name: id[0].toUpperCase() + id.slice(1),
    description: "",
    instructions: "",
    builtin: null,
    owner: "me@example.com",
    icon: "",
    worker_harness: null,
    created_by: null,
    promoted: false,
    parent_id: null,
    is_new: false,
    created_at: 0,
    updated_at: 0,
    deleted_at: Math.floor(Date.now() / 1000) - DAY,
    ...extra,
  };
}

function renderList() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ArchivedAgentsList />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  navigate.mockReset();
  for (const fn of Object.values(api)) fn.mockReset();
  window.localStorage.clear();
});

afterEach(cleanup);

it("says when there are no archived agents", async () => {
  api.listDeletedOmniAgents.mockResolvedValue([]);
  renderList();
  expect(await screen.findByText("No archived agents.")).toBeTruthy();
});

it("unarchives an agent and opens its chat", async () => {
  api.listDeletedOmniAgents.mockResolvedValueOnce([agent("drafts")]).mockResolvedValue([]);
  api.restoreOmniAgent.mockResolvedValue(agent("drafts", { deleted_at: null }));
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "drafts", conversation_id: "conv-1" });
  renderList();

  fireEvent.click(await screen.findByTestId("unarchive-agent"));
  await waitFor(() => expect(api.restoreOmniAgent).toHaveBeenCalledWith("drafts"));
  await waitFor(() => expect(navigate).toHaveBeenCalledWith(expect.stringContaining("conv-1")));
  expect(api.purgeOmniAgent).not.toHaveBeenCalled();
});

it("deletes an agent for good after confirming", async () => {
  api.listDeletedOmniAgents.mockResolvedValueOnce([agent("drafts")]).mockResolvedValue([]);
  api.purgeOmniAgent.mockResolvedValue(undefined);
  renderList();

  fireEvent.click(await screen.findByTestId("delete-archived-agent"));
  expect((await screen.findByTestId("delete-agent-summary")).textContent).toContain(
    "This cannot be undone.",
  );
  fireEvent.click(screen.getByTestId("delete-agent-confirm"));
  await waitFor(() => expect(api.purgeOmniAgent).toHaveBeenCalledWith("drafts"));
  expect(await screen.findByText("No archived agents.")).toBeTruthy();
});

it("offers only Unarchive on an agent shared with the viewer", async () => {
  api.listDeletedOmniAgents.mockResolvedValue([
    agent("desk", { owner: "alice@example.com", access: "manager", shared: true }),
  ]);
  renderList();

  const row = await screen.findByTestId("archived-agent-row");
  expect(within(row).getByTestId("unarchive-agent")).toBeTruthy();
  expect(within(row).queryByTestId("delete-archived-agent")).toBeNull();
});

it("marks agents archived longer than the retention setting as expired", async () => {
  window.localStorage.setItem("omnigent:archived-retention-days", "30");
  const now = Math.floor(Date.now() / 1000);
  api.listDeletedOmniAgents.mockResolvedValue([
    agent("old", { deleted_at: now - 40 * DAY }),
    agent("recent", { deleted_at: now - 2 * DAY }),
  ]);
  renderList();

  const rows = await screen.findAllByTestId("archived-agent-row");
  expect(within(rows[0]).queryByText("Expired")).toBeTruthy();
  expect(within(rows[1]).queryByText("Expired")).toBeNull();
});
