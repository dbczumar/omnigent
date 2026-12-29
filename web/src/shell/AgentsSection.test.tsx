import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type * as RoutingModule from "@/lib/routing";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { AgentsSection, nestAgents } from "./AgentsSection";

const navigate = vi.fn();
vi.mock("@/lib/routing", async (importOriginal) => {
  const actual = await importOriginal<typeof RoutingModule>();
  return { ...actual, useNavigate: () => navigate };
});

const api = vi.hoisted(() => ({
  listOmniAgents: vi.fn(),
  getOmniAgentThread: vi.fn(),
  promoteOmniAgent: vi.fn(),
  createOmniAgent: vi.fn(),
}));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...api,
}));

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
    icon: null,
    worker_harness: null,
    created_by: null,
    promoted: false,
    parent_id: null,
    is_new: false,
    created_at: 0,
    updated_at: 0,
    ...extra,
  };
}

const omni = agent("omni-id", { name: "Omni", builtin: "omni", icon: "starfish" });

function renderSection() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <AgentsSection />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  navigate.mockReset();
  for (const fn of Object.values(api)) fn.mockReset();
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "x", conversation_id: null });
});

afterEach(cleanup);

it("nests agents under their creator and lifts orphans to the top level", () => {
  const deploys = agent("deploys", { created_by: omni.id, parent_id: omni.id });
  const orphan = agent("orphan", { created_by: "gone", parent_id: "gone" });
  const hotfix = agent("hotfix", { created_by: "deploys", parent_id: "deploys" });
  const tree = nestAgents([omni, agent("authoring"), deploys, orphan, hotfix]);
  expect(tree.map((n) => [n.agent.id, n.children.map((c) => c.id)])).toEqual([
    ["omni-id", ["deploys", "hotfix"]],
    ["authoring", []],
    ["orphan", []],
  ]);
});

it("shows a new agent under its creator, marked new, with a caret on the creator", async () => {
  api.listOmniAgents.mockResolvedValue([
    omni,
    agent("deploys", { created_by: omni.id, parent_id: omni.id, is_new: true }),
  ]);
  renderSection();

  expect(await screen.findByTestId("sidebar-agent-deploys")).toBeTruthy();
  expect(screen.getByTestId("sidebar-agent-deploys-new").textContent).toBe("new");
  const caret = screen.getByTestId("sidebar-agent-omni-caret");
  expect(caret.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(caret);
  expect(screen.queryByTestId("sidebar-agent-deploys")).toBeNull();
});

it("collapses a creator by default once its agents aren't new", async () => {
  api.listOmniAgents.mockResolvedValue([
    omni,
    agent("deploys", { created_by: omni.id, parent_id: omni.id }),
  ]);
  renderSection();

  const caret = await screen.findByTestId("sidebar-agent-omni-caret");
  expect(caret.getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByTestId("sidebar-agent-deploys")).toBeNull();
  fireEvent.click(caret);
  expect(screen.getByTestId("sidebar-agent-deploys")).toBeTruthy();
  expect(screen.queryByTestId("sidebar-agent-deploys-new")).toBeNull();
});

it("offers the agent row actions and Promote moves the agent to the top level", async () => {
  const nested = agent("deploys", { created_by: omni.id, parent_id: omni.id, is_new: true });
  const promoted = { ...nested, parent_id: null, promoted: true, is_new: false };
  api.listOmniAgents.mockResolvedValueOnce([omni, nested]).mockResolvedValue([omni, promoted]);
  api.promoteOmniAgent.mockResolvedValue(promoted);
  renderSection();

  fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-deploys-menu"), {
    button: 0,
    ctrlKey: false,
  });
  const items = (await screen.findAllByRole("menuitem")).map((item) => item.textContent);
  expect(items).toEqual(["Promote", "Share…", "Agent settings", "Copy link", "Delete agent"]);

  fireEvent.click(screen.getByTestId("sidebar-agent-deploys-promote"));
  await waitFor(() => expect(api.promoteOmniAgent).toHaveBeenCalledWith("deploys"));
  await waitFor(() => expect(screen.queryByTestId("sidebar-agent-omni-caret")).toBeNull());
  // Now a top-level row with no "…" menu, after Omni.
  const rows = screen.getAllByTestId(/^sidebar-agent-(omni|deploys)$/).map((r) => r.dataset.testid);
  expect(rows).toEqual(["sidebar-agent-omni", "sidebar-agent-deploys"]);
  expect(screen.queryByTestId("sidebar-agent-deploys-menu")).toBeNull();
});

it("lists agents shared with the viewer under their own heading, with no row menu", async () => {
  const shared = agent("desk", {
    name: "Release desk",
    owner: "alice@example.com",
    access: "editor",
    shared: true,
  });
  api.listOmniAgents.mockResolvedValue([omni, agent("authoring"), shared]);
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "desk", conversation_id: null });
  renderSection();

  const group = await screen.findByTestId("sidebar-agents-shared");
  expect(group.textContent).toContain("Shared with me");
  expect(group.querySelector('[data-testid="sidebar-agent-desk"]')).toBeTruthy();
  expect(group.querySelector('[data-testid="sidebar-agent-authoring"]')).toBeNull();
  expect(screen.queryByTestId("sidebar-agent-desk-menu")).toBeNull();

  // An Editor without a thread yet starts one from the composer.
  fireEvent.click(screen.getByTestId("sidebar-agent-desk"));
  await waitFor(() => expect(navigate).toHaveBeenCalledWith("/?project=Release%20desk&agent=desk"));
});

it("sends a Viewer with no thread to the shared agent's page", async () => {
  const shared = agent("desk", { owner: "alice@example.com", access: "viewer", shared: true });
  api.listOmniAgents.mockResolvedValue([omni, shared]);
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "desk", conversation_id: null });
  renderSection();

  fireEvent.click(await screen.findByTestId("sidebar-agent-desk"));
  await waitFor(() => expect(navigate).toHaveBeenCalledWith("/agents/desk"));
});

it("leaves the shared heading out when nothing is shared", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("authoring")]);
  renderSection();

  expect(await screen.findByTestId("sidebar-agent-authoring")).toBeTruthy();
  expect(screen.queryByTestId("sidebar-agents-shared")).toBeNull();
});
