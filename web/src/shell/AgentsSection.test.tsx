import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { toast } from "sonner";
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from "vitest";
import type * as RoutingModule from "@/lib/routing";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import type { ScheduledTask } from "@/lib/scheduledTasksApi";
import { Toaster } from "@/components/ui/sonner";
import { AgentAvatar } from "@/components/omniAgents/AgentAvatar";
import { ApiError } from "@/lib/apiError";
import {
  getFocusedTask,
  peekNextAgentThreadFocus,
  resetTaskFocusForTesting,
} from "@/store/taskFocus";
import { AgentsSection, nestAgents } from "./AgentsSection";

const navigate = vi.fn();
vi.mock("@/lib/routing", async (importOriginal) => {
  const actual = await importOriginal<typeof RoutingModule>();
  return { ...actual, useNavigate: () => navigate };
});

const api = vi.hoisted(() => ({
  listOmniAgents: vi.fn(),
  getOmniAgentThread: vi.fn(),
  openOmniAgentTaskChat: vi.fn(),
  promoteOmniAgent: vi.fn(),
  createOmniAgent: vi.fn(),
  listDeletedOmniAgents: vi.fn(),
  deleteOmniAgent: vi.fn(),
  restoreOmniAgent: vi.fn(),
  purgeOmniAgent: vi.fn(),
  getOmniAgentsWorking: vi.fn(),
  updateOmniAgent: vi.fn(),
  saveOmniAgentOrder: vi.fn(),
}));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...api,
}));
const factory = vi.hoisted(() => ({ getTicketByNumber: vi.fn(), getTicket: vi.fn() }));
vi.mock("@/lib/factoryApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...factory,
}));
const scheduled = vi.hoisted(() => ({ listScheduledTasks: vi.fn() }));
vi.mock("@/lib/scheduledTasksApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...scheduled,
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
    icon: "",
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

function renderSection(
  onNavigate?: () => void,
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } }),
) {
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AgentsSection onNavigate={onNavigate} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  navigate.mockReset();
  for (const fn of Object.values(api)) fn.mockReset();
  for (const fn of Object.values(factory)) fn.mockReset();
  resetTaskFocusForTesting();
  // A task that can't be read opens the agent as before, naming the task in the link.
  factory.getTicketByNumber.mockRejectedValue(new ApiError("Not found", 404, null));
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "x", conversation_id: null });
  api.listDeletedOmniAgents.mockResolvedValue([]);
  api.getOmniAgentsWorking.mockResolvedValue({ agents: [], tasks: [] });
  scheduled.listScheduledTasks.mockResolvedValue([]);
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

it("opens a creator that has a new agent under it, with a caret on the creator", async () => {
  api.listOmniAgents.mockResolvedValue([
    omni,
    agent("deploys", { created_by: omni.id, parent_id: omni.id, is_new: true }),
  ]);
  renderSection();

  expect(await screen.findByTestId("sidebar-agent-deploys")).toBeTruthy();
  const caret = screen.getByTestId("sidebar-agent-omni-caret");
  expect(caret.getAttribute("aria-expanded")).toBe("true");
  fireEvent.click(caret);
  expect(screen.queryByTestId("sidebar-agent-deploys")).toBeNull();
});

it("renders no 'new' text on a new agent's row, top-level or nested", async () => {
  api.listOmniAgents.mockResolvedValue([
    omni,
    agent("authoring", { is_new: true }),
    agent("deploys", { created_by: omni.id, parent_id: omni.id, is_new: true }),
  ]);
  const { container } = renderSection();

  expect(await screen.findByTestId("sidebar-agent-deploys")).toBeTruthy();
  const topLevel = screen.getByTestId("sidebar-agent-authoring");
  const nested = screen.getByTestId("sidebar-agent-deploys");
  for (const row of [topLevel, nested]) {
    expect(row.textContent).not.toMatch(/\bnew\b/i);
  }
  expect(screen.queryByText("new", { exact: true })).toBeNull();
  expect(container.textContent).not.toMatch(/\bnew\b/);
});

it("reports each page it opens, after navigating, so a phone's drawer can close", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  const onNavigate = vi.fn(() => expect(navigate).toHaveBeenCalled());
  renderSection(onNavigate);

  fireEvent.click(await screen.findByTestId("sidebar-agent-deploys"));
  await waitFor(() => expect(onNavigate).toHaveBeenCalledTimes(1));
  expect(navigate).toHaveBeenLastCalledWith(expect.stringContaining("project=Deploys"));

  fireEvent.pointerDown(screen.getByTestId("sidebar-agent-deploys-menu"), {
    button: 0,
    ctrlKey: false,
  });
  fireEvent.click(await screen.findByTestId("sidebar-agent-deploys-settings"));
  expect(onNavigate).toHaveBeenCalledTimes(2);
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
});

it("gives an agent row's actions phone-size tap targets side by side", async () => {
  const deploys = agent("deploys");
  api.listOmniAgents.mockResolvedValue([
    omni,
    deploys,
    agent("builder", { created_by: deploys.id, parent_id: deploys.id }),
  ]);
  renderSection();

  const menu = await screen.findByTestId("sidebar-agent-deploys-menu");
  const caret = screen.getByTestId("sidebar-agent-deploys-caret");
  for (const button of [menu, caret]) expect(button).toHaveClass("mobile-touch-target");
  // Each is 44px wide on a phone: the menu sits at the edge and the caret one target in.
  expect(menu).toHaveClass("max-md:right-0");
  expect(caret).toHaveClass("max-md:right-11");
  expect(screen.getByTestId("sidebar-agent-deploys")).toHaveClass("max-md:pr-[5.5rem]");
});

it("lines up a parent row's actions menu with an ordinary row's on a phone", async () => {
  const deploys = agent("deploys");
  api.listOmniAgents.mockResolvedValue([
    omni,
    deploys,
    agent("builder", { created_by: deploys.id, parent_id: deploys.id }),
    agent("billing"),
  ]);
  renderSection();

  const parentMenu = await screen.findByTestId("sidebar-agent-deploys-menu");
  const ordinaryMenu = screen.getByTestId("sidebar-agent-billing-menu");
  for (const menu of [parentMenu, ordinaryMenu]) expect(menu).toHaveClass("max-md:right-0");
  expect(parentMenu).not.toHaveClass("max-md:right-11");
  // Wide screens keep the caret at the edge and the menu beside it.
  expect(parentMenu).toHaveClass("right-7");
  expect(ordinaryMenu).toHaveClass("right-1");
  expect(screen.getByTestId("sidebar-agent-deploys-caret")).toHaveClass("right-1");
});

it("gives Omni's caret the menu's slot, so its name keeps an ordinary row's room", async () => {
  api.listOmniAgents.mockResolvedValue([
    omni,
    agent("deploys", { created_by: omni.id, parent_id: omni.id }),
    agent("billing"),
  ]);
  renderSection();

  const caret = await screen.findByTestId("sidebar-agent-omni-caret");
  expect(caret).toHaveClass("mobile-touch-target", "right-1", "max-md:right-0");
  expect(caret).not.toHaveClass("max-md:right-11");
  const omniRow = screen.getByTestId("sidebar-agent-omni");
  for (const cls of ["pr-8", "max-md:pr-12"]) {
    expect(omniRow).toHaveClass(cls);
    expect(screen.getByTestId("sidebar-agent-billing")).toHaveClass(cls);
  }
  expect(omniRow).not.toHaveClass("max-md:pr-[5.5rem]");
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
  expect(items).toEqual([
    "Promote",
    "Rename",
    "Share…",
    "Change icon",
    "Agent settings",
    "Copy link",
    "Archive",
    "Delete",
  ]);

  fireEvent.click(screen.getByTestId("sidebar-agent-deploys-promote"));
  await waitFor(() => expect(api.promoteOmniAgent).toHaveBeenCalledWith("deploys"));
  await waitFor(() => expect(screen.queryByTestId("sidebar-agent-omni-caret")).toBeNull());
  // Now a top-level row after Omni, whose menu no longer offers Promote.
  const rows = screen.getAllByTestId(/^sidebar-agent-(omni|deploys)$/).map((r) => r.dataset.testid);
  expect(rows).toEqual(["sidebar-agent-omni", "sidebar-agent-deploys"]);
  fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-deploys-menu"), {
    button: 0,
    ctrlKey: false,
  });
  await waitFor(() => expect(screen.queryByTestId("sidebar-agent-deploys-promote")).toBeNull());
});

it("gives every top-level agent a menu whose Agent settings opens its Settings page", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("shared", { access: "viewer" })]);
  renderSection();

  fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-shared-menu"), {
    button: 0,
    ctrlKey: false,
  });
  const items = (await screen.findAllByRole("menuitem")).map((item) => item.textContent);
  expect(items).toEqual(["Share…", "Agent settings", "Copy link", "Move", "Archive", "Delete"]);
  // A viewer can't delete it.
  expect(screen.getByTestId("sidebar-agent-shared-delete").getAttribute("aria-disabled")).toBe(
    "true",
  );
  fireEvent.click(screen.getByTestId("sidebar-agent-shared-settings"));
  expect(navigate).toHaveBeenCalledWith("/agents/shared");
});

it("renames an agent from its menu and shows the new name in the nav at once", async () => {
  const deploys = agent("deploys");
  api.listOmniAgents.mockResolvedValue([omni, deploys]);
  api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) => {
    api.listOmniAgents.mockResolvedValue([omni, { ...deploys, ...patch }]);
    return { ...deploys, ...patch };
  });
  renderSection();

  fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-deploys-menu"), {
    button: 0,
    ctrlKey: false,
  });
  fireEvent.click(await screen.findByTestId("sidebar-agent-deploys-rename"));
  const input = await screen.findByTestId("rename-agent-input");
  expect(screen.getByText("Rename agent")).toBeTruthy();
  fireEvent.change(input, { target: { value: "  Releases  " } });
  fireEvent.submit(input.closest("form")!);

  await waitFor(() =>
    expect(api.updateOmniAgent).toHaveBeenCalledWith("deploys", { name: "Releases" }),
  );
  await waitFor(() =>
    expect(screen.getByTestId("sidebar-agent-deploys").textContent).toContain("Releases"),
  );
});

it("keeps an agent's page on it when the agent is renamed there", async () => {
  const deploys = agent("deploys");
  api.listOmniAgents.mockResolvedValue([omni, deploys]);
  api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) => {
    api.listOmniAgents.mockResolvedValue([omni, { ...deploys, ...patch }]);
    return { ...deploys, ...patch };
  });
  let search = "";
  function SearchProbe() {
    search = useLocation().search;
    return null;
  }
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/?project=Deploys"]}>
        <AgentsSection />
        <SearchProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const row = await screen.findByTestId("sidebar-agent-deploys");
  await waitFor(() => expect(row.getAttribute("aria-current")).toBe("page"));

  fireEvent.pointerDown(screen.getByTestId("sidebar-agent-deploys-menu"), {
    button: 0,
    ctrlKey: false,
  });
  fireEvent.click(await screen.findByTestId("sidebar-agent-deploys-rename"));
  const input = await screen.findByTestId("rename-agent-input");
  fireEvent.change(input, { target: { value: "Releases" } });
  fireEvent.submit(input.closest("form")!);

  await waitFor(() => expect(new URLSearchParams(search).get("project")).toBe("Releases"));
  await waitFor(() =>
    expect(screen.getByTestId("sidebar-agent-deploys").getAttribute("aria-current")).toBe("page"),
  );
});

it("changes an agent's icon from its menu and shows the new one in the nav at once", async () => {
  const deploys = agent("deploys", { icon: "pip" });
  api.listOmniAgents.mockResolvedValue([omni, deploys]);
  api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) => {
    // Later list reads see the saved icon, as after a reload.
    api.listOmniAgents.mockResolvedValue([omni, { ...deploys, ...patch }]);
    return { ...deploys, ...patch };
  });
  renderSection();

  fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-deploys-menu"), {
    button: 0,
    ctrlKey: false,
  });
  const items = (await screen.findAllByRole("menuitem")).map((item) => item.textContent);
  expect(items).toEqual([
    "Rename",
    "Share…",
    "Change icon",
    "Agent settings",
    "Copy link",
    "Move",
    "Archive",
    "Delete",
  ]);
  fireEvent.click(screen.getByTestId("sidebar-agent-deploys-change-icon"));
  const palette = await screen.findByTestId("sidebar-agent-deploys-icon-palette");
  fireEvent.click(within(palette).getByRole("button", { name: "ducky" }));

  await waitFor(() =>
    expect(api.updateOmniAgent).toHaveBeenCalledWith("deploys", { icon: "ducky" }),
  );
  await waitFor(() =>
    expect(screen.queryByTestId("sidebar-agent-deploys-icon-palette")).toBeNull(),
  );
  // The nav row draws the picked avatar.
  const ducky = render(<AgentAvatar icon="ducky" size={16} className="size-4" />).container;
  await waitFor(() =>
    expect(screen.getByTestId("sidebar-agent-deploys").querySelector("svg")?.outerHTML).toBe(
      ducky.querySelector("svg")?.outerHTML,
    ),
  );
});

it("highlights the agent whose thread is open", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("authoring")]);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["session", "thread-1"], { labels: { omni_agent_thread: "authoring" } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/c/thread-1"]}>
        <Routes>
          <Route path="/c/:conversationId" element={<AgentsSection />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const row = await screen.findByTestId("sidebar-agent-authoring");
  expect(row.getAttribute("aria-current")).toBe("page");
  expect(screen.getByTestId("sidebar-agent-omni").getAttribute("aria-current")).toBeNull();
});

it("highlights an agent on its page before its thread exists", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("authoring")]);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/?project=Omni"]}>
        <AgentsSection />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const row = await screen.findByTestId("sidebar-agent-omni");
  await waitFor(() => expect(row.getAttribute("aria-current")).toBe("page"));
  expect(screen.getByTestId("sidebar-agent-authoring").getAttribute("aria-current")).toBeNull();
});

it("highlights a shared agent on its page by id, not a same-named agent of the viewer's", async () => {
  const mine = agent("desk-mine", { name: "Desk" });
  const shared = agent("desk-shared", { name: "Desk", owner: "alice@example.com", shared: true });
  api.listOmniAgents.mockResolvedValue([omni, mine, shared]);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/?project=Desk&agent=desk-shared"]}>
        <AgentsSection />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const row = await screen.findByTestId("sidebar-agent-desk-shared");
  await waitFor(() => expect(row.getAttribute("aria-current")).toBe("page"));
  expect(screen.getByTestId("sidebar-agent-desk-mine").getAttribute("aria-current")).toBeNull();
});

it('opens the new-agent chat from "+" with no dialog and no agent created', async () => {
  api.listOmniAgents.mockResolvedValue([omni]);
  renderSection();

  fireEvent.click(await screen.findByTestId("sidebar-agents-new"));
  expect(navigate).toHaveBeenCalledWith("/?new-agent=1");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(api.createOmniAgent).not.toHaveBeenCalled();
});

it("gives Omni no menu, since it can only be reset", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("authoring")]);
  renderSection();
  expect(await screen.findByTestId("sidebar-agent-authoring-menu")).toBeTruthy();
  expect(screen.queryByTestId("sidebar-agent-omni-menu")).toBeNull();
});

function openMenu(id: string) {
  return screen
    .findByTestId(`sidebar-agent-${id}-menu`)
    .then((menu) => fireEvent.pointerDown(menu, { button: 0, ctrlKey: false }));
}

it("archives from the menu and offers Undo", async () => {
  const authoring = agent("authoring");
  api.listOmniAgents
    .mockResolvedValueOnce([omni, authoring])
    .mockResolvedValueOnce([omni])
    .mockResolvedValue([omni, authoring]);
  api.deleteOmniAgent.mockResolvedValue(authoring);
  api.restoreOmniAgent.mockResolvedValue(authoring);
  render(<Toaster />);
  onTestFinished(() => {
    toast.dismiss();
  });
  renderSection();

  await openMenu("authoring");
  fireEvent.click(await screen.findByTestId("sidebar-agent-authoring-archive"));
  await waitFor(() => expect(api.deleteOmniAgent).toHaveBeenCalledWith("authoring"));
  expect(api.purgeOmniAgent).not.toHaveBeenCalled();
  await waitFor(() => expect(screen.queryByTestId("sidebar-agent-authoring")).toBeNull());
  expect(await screen.findByText("Archived Authoring")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await waitFor(() => expect(api.restoreOmniAgent).toHaveBeenCalledWith("authoring"));
  expect(await screen.findByTestId("sidebar-agent-authoring")).toBeTruthy();
});

it("deletes for good only after confirming, with no Undo", async () => {
  const authoring = agent("authoring");
  api.listOmniAgents.mockResolvedValueOnce([omni, authoring]).mockResolvedValue([omni]);
  api.purgeOmniAgent.mockResolvedValue(undefined);
  render(<Toaster />);
  onTestFinished(() => {
    toast.dismiss();
  });
  renderSection();

  await openMenu("authoring");
  fireEvent.click(await screen.findByTestId("sidebar-agent-authoring-delete"));
  const summary = await screen.findByTestId("delete-agent-summary");
  expect(summary.textContent).toContain("This cannot be undone.");
  expect(api.purgeOmniAgent).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("delete-agent-confirm"));
  await waitFor(() => expect(api.purgeOmniAgent).toHaveBeenCalledWith("authoring"));
  expect(api.deleteOmniAgent).not.toHaveBeenCalled();
  await waitFor(() => expect(screen.queryByTestId("delete-agent-dialog")).toBeNull());
  await waitFor(() => expect(screen.queryByTestId("sidebar-agent-authoring")).toBeNull());
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
});

it("leaves the page of an agent deleted for good", async () => {
  const authoring = agent("authoring");
  api.listOmniAgents.mockResolvedValueOnce([omni, authoring]).mockResolvedValue([omni]);
  api.purgeOmniAgent.mockResolvedValue(undefined);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/?project=Authoring"]}>
        <AgentsSection />
      </MemoryRouter>
    </QueryClientProvider>,
  );

  await openMenu("authoring");
  fireEvent.click(await screen.findByTestId("sidebar-agent-authoring-delete"));
  fireEvent.click(await screen.findByTestId("delete-agent-confirm"));
  await waitFor(() => expect(navigate).toHaveBeenCalledWith("/"));
});

it("shows the delete error and keeps the dialog open", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("authoring")]);
  api.purgeOmniAgent.mockRejectedValue(new Error("Only its owner can delete an agent"));
  renderSection();

  await openMenu("authoring");
  fireEvent.click(await screen.findByTestId("sidebar-agent-authoring-delete"));
  fireEvent.click(await screen.findByTestId("delete-agent-confirm"));
  expect(await screen.findByText(/Only its owner can delete/)).toBeTruthy();
  expect(screen.getByTestId("delete-agent-dialog")).toBeTruthy();
});

it("lets a Manager archive but not delete an agent shared with the viewer", async () => {
  api.listOmniAgents.mockResolvedValue([
    omni,
    agent("desk", { owner: "alice@example.com", access: "manager", shared: true }),
  ]);
  renderSection();

  await openMenu("desk");
  expect(await screen.findByTestId("sidebar-agent-desk-archive")).toBeTruthy();
  expect(screen.getByTestId("sidebar-agent-desk-delete").hasAttribute("data-disabled")).toBe(true);
});

it("no longer lists archived agents in the sidebar", async () => {
  api.listOmniAgents.mockResolvedValue([omni]);
  api.listDeletedOmniAgents.mockResolvedValue([agent("drafts", { deleted_at: 100 })]);
  renderSection();
  await screen.findByTestId("sidebar-agent-omni");
  expect(screen.queryByTestId("sidebar-agents-deleted")).toBeNull();
  expect(screen.queryByTestId("sidebar-agent-drafts")).toBeNull();
});

it("lists agents shared with the viewer under their own heading", async () => {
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

  // An Editor can open its settings but can't share or delete it.
  fireEvent.pointerDown(screen.getByTestId("sidebar-agent-desk-menu"), {
    button: 0,
    ctrlKey: false,
  });
  expect(
    (await screen.findByTestId("sidebar-agent-desk-share")).hasAttribute("data-disabled"),
  ).toBe(true);
  expect(screen.getByTestId("sidebar-agent-desk-delete").hasAttribute("data-disabled")).toBe(true);
  fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });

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

it("confirms Copy link in a nested agent's menu", async () => {
  const writeText = vi.fn().mockResolvedValue(undefined);
  const original = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
  try {
    api.listOmniAgents.mockResolvedValue([
      omni,
      agent("deploys", { created_by: omni.id, parent_id: omni.id, is_new: true }),
    ]);
    render(<Toaster />);
    renderSection();

    fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-deploys-menu"), {
      button: 0,
      ctrlKey: false,
    });
    fireEvent.click(await screen.findByTestId("sidebar-agent-deploys-copy-link"));
    expect(await screen.findByText("Link copied")).toBeTruthy();
    expect(writeText).toHaveBeenCalledWith(`${window.location.origin}/?project=Deploys`);
  } finally {
    toast.dismiss();
    if (original) Object.defineProperty(navigator, "clipboard", original);
    else delete (navigator as { clipboard?: unknown }).clipboard;
  }
});

it("shows an agent's entry when its row is hovered", async () => {
  api.listOmniAgents.mockResolvedValue([
    omni,
    agent("release", {
      name: "Release desk",
      description: "Cuts and ships releases",
      owner: "alice.smith@example.com",
      managers: ["bob.jones@example.com"],
      shared: true,
      access: "manager",
    }),
  ]);
  renderSection();

  const row = await screen.findByTestId("sidebar-agent-release");
  fireEvent.focus(row);
  const entry = await screen.findByTestId("sidebar-agent-release-entry");
  expect(entry).toHaveTextContent("Release desk");
  expect(entry).toHaveTextContent("Cuts and ships releases");
  expect(entry).toHaveTextContent("OwnerAlice Smith");
  expect(entry).toHaveTextContent("ManagersBob Jones");
  // No results of finished work, such as tasks done or PRs merged.
  expect(entry).not.toHaveTextContent(/merged|done|activity/i);
});

it("spins an agent's row while the server says one of its sessions has a turn running", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  api.getOmniAgentsWorking.mockResolvedValue({
    agents: ["deploys"],
    tasks: [{ project_id: "deploys", ticket_id: "t1" }],
  });
  renderSection();

  const working = await screen.findByTestId("sidebar-agent-deploys-working");
  expect(working.getAttribute("aria-label")).toBe("Deploys is working");
  expect(within(working).getByTestId("running-dot")).toBeTruthy();
  expect(screen.queryByTestId("sidebar-agent-omni-working")).toBeNull();
});

it("pills an agent's row with how many of its tasks wait on the viewer", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys"), agent("billing")]);
  api.getOmniAgentsWorking.mockResolvedValue({
    agents: ["deploys"],
    tasks: [],
    needs_you: { deploys: [4, 9] },
  });
  renderSection();

  const pill = await screen.findByTestId("sidebar-agent-deploys-needs-you");
  expect(within(pill).getByTestId("attention-count").textContent).toBe("2");
  expect(pill.textContent).toContain("2 tasks need you");
  // Waiting on the viewer and working at once shows both.
  expect(screen.getByTestId("sidebar-agent-deploys-working")).toBeTruthy();
  expect(screen.queryByTestId("sidebar-agent-billing-needs-you")).toBeNull();
  expect(screen.queryByTestId("sidebar-agent-omni-needs-you")).toBeNull();
});

it("rolls a collapsed creator's agents' waiting tasks up to its row", async () => {
  api.listOmniAgents.mockResolvedValue([
    omni,
    agent("deploys", { created_by: omni.id, parent_id: omni.id }),
    agent("billing", { created_by: omni.id, parent_id: omni.id }),
  ]);
  api.getOmniAgentsWorking.mockResolvedValue({
    agents: [],
    tasks: [],
    needs_you: { "omni-id": [1], deploys: [4], billing: [7, 8] },
    // Omni's task 1 waits through deploys' task 4, so the two are one question.
    needs_you_asks: {
      "omni-id": ["deploys:t4"],
      deploys: ["deploys:t4"],
      billing: ["billing:t7", "billing:t8"],
    },
  });
  renderSection();

  const rolled = await screen.findByTestId("sidebar-agent-omni-needs-you");
  expect(within(rolled).getByTestId("attention-count").textContent).toBe("3");
  fireEvent.click(screen.getByTestId("sidebar-agent-omni-caret"));
  expect(
    within(screen.getByTestId("sidebar-agent-omni-needs-you")).getByTestId("attention-count")
      .textContent,
  ).toBe("1");
  expect(
    within(screen.getByTestId("sidebar-agent-billing-needs-you")).getByTestId("attention-count")
      .textContent,
  ).toBe("2");
  expect(
    within(screen.getByTestId("sidebar-agent-deploys-needs-you")).getByTestId("attention-count")
      .textContent,
  ).toBe("1");
});

it("opens a collapsed creator's group when only its agents wait on the viewer", async () => {
  api.listOmniAgents.mockResolvedValue([
    omni,
    agent("deploys", { created_by: omni.id, parent_id: omni.id }),
  ]);
  api.getOmniAgentsWorking.mockResolvedValue({
    agents: [],
    tasks: [],
    needs_you: { deploys: [4] },
  });
  renderSection();

  await screen.findByTestId("sidebar-agent-omni-needs-you");
  expect(screen.queryByTestId("sidebar-agent-deploys")).toBeNull();
  fireEvent.click(screen.getByTestId("sidebar-agent-omni"));
  expect(await screen.findByTestId("sidebar-agent-deploys-needs-you")).toBeTruthy();
});

it("opens an agent's thread on its oldest task waiting on the viewer", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys"), agent("billing")]);
  api.getOmniAgentsWorking.mockResolvedValue({
    agents: [],
    tasks: [],
    needs_you: { deploys: [4, 9] },
  });
  api.getOmniAgentThread.mockImplementation(async (id: string) => ({
    agent_id: id,
    conversation_id: `thread-${id}`,
  }));
  renderSection();

  await screen.findByTestId("sidebar-agent-deploys-needs-you");
  fireEvent.click(screen.getByTestId("sidebar-agent-deploys"));
  await waitFor(() => expect(navigate).toHaveBeenLastCalledWith("/c/thread-deploys?task=T-4"));
  fireEvent.click(screen.getByTestId("sidebar-agent-billing"));
  await waitFor(() => expect(navigate).toHaveBeenLastCalledWith("/c/thread-billing"));
});

function waitingTask(number: number) {
  factory.getTicketByNumber.mockImplementation(async (projectId: string, ref: string) => {
    expect(ref).toBe(`T-${number}`);
    return { id: `ticket-${number}`, project_id: projectId, number };
  });
  factory.getTicket.mockResolvedValue({ title: "Pick a color" });
  api.getOmniAgentsWorking.mockResolvedValue({
    agents: [],
    tasks: [],
    needs_you: { deploys: [number] },
  });
}

it("opens an agent on its waiting task's own chat, with the task shown", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  waitingTask(4);
  api.openOmniAgentTaskChat.mockResolvedValue({
    conversation_id: "task-chat-4",
    created: false,
    launch: null,
  });
  renderSection();

  await screen.findByTestId("sidebar-agent-deploys-needs-you");
  fireEvent.click(screen.getByTestId("sidebar-agent-deploys"));
  await waitFor(() => expect(navigate).toHaveBeenLastCalledWith("/c/task-chat-4"));
  expect(getFocusedTask("task-chat-4")).toMatchObject({ ticketId: "ticket-4", number: 4 });
});

it("opens the waiting task when tapped before the first answer says it waits", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  waitingTask(4);
  let answer: (value: unknown) => void = () => {};
  api.getOmniAgentsWorking.mockReturnValue(
    new Promise((resolve) => {
      answer = resolve;
    }),
  );
  api.openOmniAgentTaskChat.mockResolvedValue({
    conversation_id: "task-chat-4",
    created: false,
    launch: null,
  });
  renderSection();

  fireEvent.click(await screen.findByTestId("sidebar-agent-deploys"));
  await act(async () => answer({ agents: [], tasks: [], needs_you: { deploys: [4] } }));
  await waitFor(() => expect(navigate).toHaveBeenLastCalledWith("/c/task-chat-4"));
  expect(getFocusedTask("task-chat-4")).toMatchObject({ ticketId: "ticket-4", number: 4 });
});

it("opens only the latest of two taps made before the first answer", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys"), agent("billing")]);
  let answer: (value: unknown) => void = () => {};
  api.getOmniAgentsWorking.mockReturnValue(
    new Promise((resolve) => {
      answer = resolve;
    }),
  );
  api.getOmniAgentThread.mockImplementation(async (id: string) => ({
    agent_id: id,
    conversation_id: `thread-${id}`,
  }));
  renderSection();

  fireEvent.click(await screen.findByTestId("sidebar-agent-deploys"));
  fireEvent.click(screen.getByTestId("sidebar-agent-billing"));
  await act(async () => answer({ agents: [], tasks: [], needs_you: {} }));
  await waitFor(() => expect(navigate).toHaveBeenCalledWith("/c/thread-billing"));
  expect(navigate).toHaveBeenCalledTimes(1);
});

it("opens the agent as usual when the first answer fails", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  api.getOmniAgentsWorking.mockRejectedValue(new ApiError("Busy", 503, null));
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "deploys", conversation_id: "thread-1" });
  renderSection();

  fireEvent.click(await screen.findByTestId("sidebar-agent-deploys"));
  await waitFor(() => expect(navigate).toHaveBeenLastCalledWith("/c/thread-1"));
});

it("opens an agent with no chat about its waiting task in the viewer's thread on it", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  waitingTask(4);
  api.openOmniAgentTaskChat.mockRejectedValue(new ApiError("No chat", 404, null));
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "deploys", conversation_id: "thread-1" });
  renderSection();

  await screen.findByTestId("sidebar-agent-deploys-needs-you");
  fireEvent.click(screen.getByTestId("sidebar-agent-deploys"));
  await waitFor(() => expect(navigate).toHaveBeenLastCalledWith("/c/thread-1"));
  expect(getFocusedTask("thread-1")).toMatchObject({ ticketId: "ticket-4" });
});

it("opens an agent the viewer has no thread with on its new chat, queued on the waiting task", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  waitingTask(4);
  api.openOmniAgentTaskChat.mockRejectedValue(new ApiError("No chat", 404, null));
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "deploys", conversation_id: null });
  renderSection();

  await screen.findByTestId("sidebar-agent-deploys-needs-you");
  fireEvent.click(screen.getByTestId("sidebar-agent-deploys"));
  await waitFor(() => expect(navigate).toHaveBeenLastCalledWith("/?project=Deploys&agent=deploys"));
  expect(peekNextAgentThreadFocus("deploys")).toMatchObject({
    ticketId: "ticket-4",
    title: "Pick a color",
  });
});

it("drops an agent's pill once nothing waits on the viewer", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  api.getOmniAgentsWorking.mockResolvedValue({
    agents: [],
    tasks: [],
    needs_you: { deploys: [4] },
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  renderSection(undefined, client);

  await screen.findByTestId("sidebar-agent-deploys-needs-you");
  api.getOmniAgentsWorking.mockResolvedValue({ agents: [], tasks: [], needs_you: {} });
  await act(() => client.refetchQueries({ queryKey: ["omni-agents-working"] }));
  await waitFor(() => expect(screen.queryByTestId("sidebar-agent-deploys-needs-you")).toBeNull());
});

it("keeps an agent past the cap listed while a task waits on the viewer", async () => {
  const many = Array.from({ length: 10 }, (_, i) => agent(`agent${i}`));
  api.listOmniAgents.mockResolvedValue([omni, ...many]);
  api.getOmniAgentsWorking.mockResolvedValue({ agents: [], tasks: [], needs_you: { agent9: [2] } });
  renderSection();

  expect(await screen.findByTestId("sidebar-agent-agent9-needs-you")).toBeTruthy();
  expect(screen.queryByTestId("sidebar-agent-agent8")).toBeNull();
});

it("spins an agent's row from its loaded chat's turn before the next poll, and stops after", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const chat = (status: string, extra: object = {}) => ({
    pages: [{ data: [{ id: "c1", project_id: "deploys", status, ...extra }], has_more: false }],
    pageParams: [undefined],
  });
  renderSection(undefined, client);
  await screen.findByTestId("sidebar-agent-deploys");
  expect(screen.queryByTestId("sidebar-agent-deploys-working")).toBeNull();

  act(() => client.setQueryData(["conversations", "sidebar"], chat("running")));
  expect(await screen.findByTestId("sidebar-agent-deploys-working")).toBeTruthy();

  // Waiting on a person's approval isn't working; neither is an ended turn.
  act(() =>
    client.setQueryData(
      ["conversations", "sidebar"],
      chat("running", { pending_elicitations_count: 1 }),
    ),
  );
  await waitFor(() => expect(screen.queryByTestId("sidebar-agent-deploys-working")).toBeNull());
  act(() => client.setQueryData(["conversations", "sidebar"], chat("running")));
  expect(await screen.findByTestId("sidebar-agent-deploys-working")).toBeTruthy();
  act(() => client.setQueryData(["conversations", "sidebar"], chat("idle")));
  await waitFor(() => expect(screen.queryByTestId("sidebar-agent-deploys-working")).toBeNull());
});

it("opens the agent's project share form from its row's Share…", async () => {
  vi.stubGlobal("fetch", async (input: RequestInfo | URL) => {
    const path = new URL(String(input), "http://localhost").pathname;
    const body = path.endsWith("/factory")
      ? { enabled: true }
      : { data: [], next_cursor: null, grantable_levels: ["viewer", "editor", "manager"] };
    return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  });
  onTestFinished(() => {
    vi.unstubAllGlobals();
  });
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  renderSection();

  fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-deploys-menu"), {
    button: 0,
    ctrlKey: false,
  });
  fireEvent.click(await screen.findByTestId("sidebar-agent-deploys-share"));
  const form = await screen.findByTestId("factory-share-dialog");
  expect(within(form).getByRole("heading", { name: "Share Deploys" })).toBeInTheDocument();
  expect(within(form).getByTestId("factory-share-warning")).toHaveTextContent(
    "They'll be able to act as you.",
  );
});

it("moves an agent from its row menu, showing the new order at once and saving it", async () => {
  const listed = [omni, agent("deploys"), agent("docs"), agent("triage")];
  api.listOmniAgents.mockResolvedValue(listed);
  let finishSave = () => {};
  api.saveOmniAgentOrder.mockReturnValue(
    new Promise<void>((done) => {
      finishSave = done;
    }),
  );
  renderSection();
  const order = () =>
    screen
      .getAllByTestId(/^sidebar-agent-(omni|deploys|docs|triage)$/)
      .map((row) => row.dataset.testid);

  // Omni stays first, so its row has no menu to move it with.
  await screen.findByTestId("sidebar-agent-triage");
  expect(screen.queryByTestId("sidebar-agent-omni-menu")).toBeNull();
  fireEvent.pointerDown(screen.getByTestId("sidebar-agent-deploys-menu"), { button: 0 });
  fireEvent.keyDown(await screen.findByTestId("sidebar-agent-deploys-move"), { key: "ArrowRight" });
  expect(await screen.findByRole("menuitem", { name: "Move up" })).toHaveAttribute("data-disabled");
  fireEvent.click(screen.getByRole("menuitem", { name: "Move to bottom" }));

  await waitFor(() =>
    expect(api.saveOmniAgentOrder).toHaveBeenCalledWith(["docs", "triage", "deploys"]),
  );
  expect(order()).toEqual([
    "sidebar-agent-omni",
    "sidebar-agent-docs",
    "sidebar-agent-triage",
    "sidebar-agent-deploys",
  ]);
  api.listOmniAgents.mockResolvedValue([omni, listed[2], listed[3], listed[1]]);
  await act(async () => finishSave());
  await waitFor(() => expect(api.listOmniAgents).toHaveBeenCalledTimes(2));
  expect(order()).toEqual([
    "sidebar-agent-omni",
    "sidebar-agent-docs",
    "sidebar-agent-triage",
    "sidebar-agent-deploys",
  ]);
});

it("restores the order when saving it fails", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys"), agent("docs")]);
  api.saveOmniAgentOrder.mockRejectedValue(new Error("offline"));
  renderSection();
  fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-docs-menu"), { button: 0 });
  fireEvent.keyDown(await screen.findByTestId("sidebar-agent-docs-move"), { key: "ArrowRight" });
  fireEvent.click(await screen.findByRole("menuitem", { name: "Move up" }));
  await waitFor(() => expect(api.saveOmniAgentOrder).toHaveBeenCalledWith(["docs", "deploys"]));
  await waitFor(() =>
    expect(
      screen.getAllByTestId(/^sidebar-agent-(deploys|docs)$/).map((row) => row.dataset.testid),
    ).toEqual(["sidebar-agent-deploys", "sidebar-agent-docs"]),
  );
});

/** Top-level agents agent01 to agentNN, after Omni. */
function manyAgents(count: number, extra: Partial<OmniAgent> = {}) {
  return [
    omni,
    ...Array.from({ length: count }, (_, i) =>
      agent(`agent${String(i + 1).padStart(2, "0")}`, extra),
    ),
  ];
}

it("lists the first 8 top-level agents, Omni included, with Show more for the rest", async () => {
  api.listOmniAgents.mockResolvedValue(manyAgents(29));
  renderSection();

  await screen.findByTestId("sidebar-agent-agent07");
  expect(screen.getByTestId("sidebar-agent-omni")).toBeTruthy();
  expect(screen.queryByTestId("sidebar-agent-agent08")).toBeNull();
  expect(screen.queryByTestId("sidebar-agent-agent29")).toBeNull();

  fireEvent.click(screen.getByTestId("agent-show-more"));
  expect(await screen.findByTestId("sidebar-agent-agent29")).toBeTruthy();
  expect(screen.getByTestId("sidebar-agent-agent08")).toBeTruthy();
  expect(screen.queryByTestId("agent-show-more")).toBeNull();
});

it("keeps the open, working, and new agents listed past the cap", async () => {
  api.listOmniAgents.mockResolvedValue(
    manyAgents(29).map((a) => (a.id === "agent20" ? { ...a, is_new: true } : a)),
  );
  api.getOmniAgentsWorking.mockResolvedValue({
    agents: ["agent15"],
    tasks: [{ project_id: "agent15", ticket_id: "t1" }],
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["session", "thread-1"], { labels: { omni_agent_thread: "agent25" } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/c/thread-1"]}>
        <Routes>
          <Route path="/c/:conversationId" element={<AgentsSection />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );

  expect(await screen.findByTestId("sidebar-agent-agent15-working")).toBeTruthy();
  expect(screen.getByTestId("sidebar-agent-agent20")).toBeTruthy();
  expect(screen.getByTestId("sidebar-agent-agent25").getAttribute("aria-current")).toBe("page");
  expect(screen.queryByTestId("sidebar-agent-agent12")).toBeNull();
  expect(screen.getByTestId("agent-show-more")).toBeTruthy();
});

it("saves a reorder made while collapsed with the hidden agents kept in place", async () => {
  api.listOmniAgents.mockResolvedValue(manyAgents(29));
  api.saveOmniAgentOrder.mockResolvedValue(undefined);
  renderSection();

  fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-agent03-menu"), { button: 0 });
  fireEvent.keyDown(await screen.findByTestId("sidebar-agent-agent03-move"), { key: "ArrowRight" });
  fireEvent.click(await screen.findByRole("menuitem", { name: "Move to bottom" }));

  await waitFor(() => expect(api.saveOmniAgentOrder).toHaveBeenCalledTimes(1));
  const expected = Array.from({ length: 29 }, (_, i) => `agent${String(i + 1).padStart(2, "0")}`);
  expect(api.saveOmniAgentOrder.mock.calls[0][0]).toEqual([
    ...expected.filter((id) => id !== "agent03"),
    "agent03",
  ]);
});

it("keeps an agent moved past the cap listed", async () => {
  const agents = manyAgents(29);
  api.listOmniAgents.mockResolvedValue(agents);
  api.saveOmniAgentOrder.mockImplementation(async (ids: string[]) => {
    const byId = new Map(agents.map((a) => [a.id, a]));
    api.listOmniAgents.mockResolvedValue([omni, ...ids.map((id) => byId.get(id)!)]);
  });
  renderSection();

  fireEvent.pointerDown(await screen.findByTestId("sidebar-agent-agent03-menu"), { button: 0 });
  fireEvent.keyDown(await screen.findByTestId("sidebar-agent-agent03-move"), { key: "ArrowRight" });
  fireEvent.click(await screen.findByRole("menuitem", { name: "Move to bottom" }));

  await waitFor(() => expect(api.saveOmniAgentOrder).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByTestId("sidebar-agent-agent08")).toBeTruthy());
  expect(screen.getByTestId("sidebar-agent-agent03")).toBeTruthy();
  expect(screen.queryByTestId("sidebar-agent-agent20")).toBeNull();
});

it("reveals an agent row's menu on hover or focus, not at rest on desktop", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  renderSection();

  const menu = await screen.findByTestId("sidebar-agent-deploys-menu");
  // The menu sits in the row's group/agent; touch screens of any width keep it shown.
  expect(menu.parentElement).toHaveClass("group/agent");
  for (const cls of [
    "md:opacity-0",
    "md:group-hover/agent:opacity-100",
    "md:group-has-[:focus-visible]/agent:opacity-100",
    "pointer-coarse:opacity-100",
  ]) {
    expect(menu).toHaveClass(cls);
  }
});

it("keeps Omni's spinner in the same column as other agents' spinners", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys")]);
  renderSection();

  // Omni has no menu, but its row keeps the menu's slot so the spinners line up.
  const omniRow = await screen.findByTestId("sidebar-agent-omni");
  const otherRow = screen.getByTestId("sidebar-agent-deploys");
  for (const cls of ["pr-8", "max-md:pr-12"]) {
    expect(omniRow).toHaveClass(cls);
    expect(otherRow).toHaveClass(cls);
  }
});

it("spins an agent's row while one of its automations' runs is going, and no other", async () => {
  api.listOmniAgents.mockResolvedValue([omni, agent("deploys"), agent("billing")]);
  const automation = (id: string, projectId: string, lastRunStatus: string) =>
    ({
      id,
      name: `${projectId} sweep`,
      prompt: "Post the status summary.",
      sessionMode: "new",
      rrule: "FREQ=MINUTELY;INTERVAL=15",
      projectId,
      omniAgentId: projectId,
      lastRunStatus,
      checking: false,
    }) as unknown as ScheduledTask;
  scheduled.listScheduledTasks.mockResolvedValue([
    automation("sweep-1", "deploys", "running"),
    automation("sweep-2", "billing", "succeeded"),
  ]);
  renderSection();

  const working = await screen.findByTestId("sidebar-agent-deploys-working");
  expect(within(working).getByTestId("running-dot")).toBeTruthy();
  expect(screen.queryByTestId("sidebar-agent-billing-working")).toBeNull();
});
