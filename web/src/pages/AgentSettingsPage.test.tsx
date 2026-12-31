import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/apiError";
import type * as AvailableAgentsApi from "@/hooks/useAvailableAgents";
import type * as ConversationsApi from "@/hooks/useConversations";
import type * as HostsApi from "@/hooks/useHosts";
import type * as FactoryApi from "@/lib/factoryApi";
import type * as OmniAgentsApi from "@/lib/omniAgentsApi";
import type {
  OmniAgent,
  OmniAgentSkill,
  OmniAgentSkillDetail,
  OmniAgentSlackApp,
  OmniAgentSpend,
  WorkerHarnessSetting,
} from "@/lib/omniAgentsApi";

const api = vi.hoisted(() => ({
  getOmniAgent: vi.fn(),
  updateOmniAgent: vi.fn(),
  resetOmni: vi.fn(),
  getOmniAgentThread: vi.fn(),
  getOmniAgentSpend: vi.fn(),
  getOmniAgentSources: vi.fn(),
  readFactorySettings: vi.fn(),
  updateMandate: vi.fn(),
  deleteOmniAgent: vi.fn(),
  purgeOmniAgent: vi.fn(),
  getWorkerHarness: vi.fn(),
  setWorkerHarness: vi.fn(),
  useHosts: vi.fn(),
  getOmniAgentSlackApp: vi.fn(),
  addOmniAgentToSlack: vi.fn(),
  removeOmniAgentFromSlack: vi.fn(),
  listOmniAgentSkills: vi.fn(),
  getOmniAgentSkill: vi.fn(),
  updateOmniAgentSkill: vi.fn(),
  deleteOmniAgentSkill: vi.fn(),
  listOmniAgentStandingApprovals: vi.fn(),
  revokeOmniAgentStandingApproval: vi.fn(),
  viewerId: vi.fn<() => string | null>(),
  useSession: vi.fn(),
  useAgentLaunchDefaults: vi.fn(),
  useProjectConfig: vi.fn(),
  useAvailableAgents: vi.fn(),
}));

vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApi>()),
  getOmniAgent: api.getOmniAgent,
  updateOmniAgent: api.updateOmniAgent,
  resetOmni: api.resetOmni,
  getOmniAgentThread: api.getOmniAgentThread,
  getOmniAgentSpend: api.getOmniAgentSpend,
  getOmniAgentSources: api.getOmniAgentSources,
  deleteOmniAgent: api.deleteOmniAgent,
  purgeOmniAgent: api.purgeOmniAgent,
  getWorkerHarness: api.getWorkerHarness,
  setWorkerHarness: api.setWorkerHarness,
  getOmniAgentSlackApp: api.getOmniAgentSlackApp,
  addOmniAgentToSlack: api.addOmniAgentToSlack,
  removeOmniAgentFromSlack: api.removeOmniAgentFromSlack,
  listOmniAgentSkills: api.listOmniAgentSkills,
  getOmniAgentSkill: api.getOmniAgentSkill,
  updateOmniAgentSkill: api.updateOmniAgentSkill,
  deleteOmniAgentSkill: api.deleteOmniAgentSkill,
  listOmniAgentStandingApprovals: api.listOmniAgentStandingApprovals,
  revokeOmniAgentStandingApproval: api.revokeOmniAgentStandingApproval,
}));
vi.mock("@/lib/factoryApi", async (importOriginal) => ({
  ...(await importOriginal<typeof FactoryApi>()),
  updateMandate: api.updateMandate,
}));
// The signed-in person, which the real hook reads from the server.
vi.mock("@/hooks/useViewerId", () => ({ useViewerId: () => api.viewerId() }));
vi.mock("@/projectHome/useFactoryProject", () => ({
  readFactorySettings: api.readFactorySettings,
}));
// The page reads the owner's hosts for the Model group; the host list is set per test.
vi.mock("@/hooks/useHosts", async (importOriginal) => ({
  ...(await importOriginal<typeof HostsApi>()),
  useHosts: api.useHosts,
}));
// The agent's chat, whose host the Model group shows; set per test.
vi.mock("@/hooks/useSession", () => ({ useSession: api.useSession }));
// What the server resolves "Default" to; its fetch has its own suite.
vi.mock("@/hooks/useAgentLaunchDefaults", () => ({
  useAgentLaunchDefaults: api.useAgentLaunchDefaults,
}));
// The project's saved chat agent, whose harness the saved model and effort apply to.
vi.mock("@/hooks/useConversations", async (importOriginal) => ({
  ...(await importOriginal<typeof ConversationsApi>()),
  useProjectConfig: api.useProjectConfig,
}));
vi.mock("@/hooks/useAvailableAgents", async (importOriginal) => ({
  ...(await importOriginal<typeof AvailableAgentsApi>()),
  useAvailableAgents: api.useAvailableAgents,
}));
// The real dialogs have their own suites; here only that the page opens them matters.
vi.mock("@/projectHome/FactoryMandateDialog", () => ({
  FactoryMandateDialog: ({ projectId }: { projectId: string }) => (
    <div data-testid="mandate-dialog">{projectId}</div>
  ),
}));
vi.mock("@/projectHome/FactoryShareDialog", () => ({
  AgentShareForm: ({ agent: shared }: { agent: OmniAgent }) => (
    <div data-testid="share-dialog" data-access={shared.access ?? "owner"}>
      {shared.project_id}
    </div>
  ),
}));

const { AgentSettingsPage } = await import("./AgentSettingsPage");

function agent(overrides: Partial<OmniAgent> = {}): OmniAgent {
  return {
    object: "omni_agent",
    id: "a1",
    project_id: "a1",
    name: "Release helper",
    description: "ships releases",
    instructions: "Be brief.",
    builtin: null,
    owner: "me@example.com",
    identity: "me@example.com",
    access: "owner",
    icon: "",
    worker_harness: null,
    created_at: 0,
    updated_at: 0,
    ...overrides,
  };
}

function spend(overrides: Partial<OmniAgentSpend> = {}): OmniAgentSpend {
  return {
    object: "omni_agent.spend",
    agent_id: "a1",
    unit: "micro_usd",
    month: "2026-12",
    tracked: true,
    spent_micros: 312_400_000,
    approximation_reasons: [],
    limit_micros: null,
    remaining_micros: null,
    over_limit: false,
    tasks: { status: "ready", days: 29, by_task: {} },
    ...overrides,
  };
}

function workerHarness(
  worker_harness = "claude-native",
  overrides: Partial<WorkerHarnessSetting> = {},
): WorkerHarnessSetting {
  return {
    object: "omni_agent.worker_harness",
    agent_id: "a1",
    worker_harness,
    is_default: worker_harness === "claude-native",
    options: [
      { harness: "claude-native", name: "Claude", ready: true },
      { harness: "codex-native", name: "Codex", ready: true },
      { harness: "pi-native", name: "Pi", ready: false },
    ],
    ...overrides,
  };
}

function slackApp(overrides: Partial<OmniAgentSlackApp> = {}): OmniAgentSlackApp {
  return {
    object: "omni_agent.slack_app",
    state: "none",
    available: true,
    unavailable_reason: null,
    can_add: true,
    ...overrides,
  };
}

function renderPage(id = "a1", search = "", queryDefaults: object = { retry: false }) {
  const queryClient = new QueryClient({ defaultOptions: { queries: queryDefaults } });
  const invalidate = vi.spyOn(queryClient, "invalidateQueries");
  const resetQueries = vi.spyOn(queryClient, "resetQueries");
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/agents/${id}${search}`]}>
        <Routes>
          <Route path="/agents/:agentId" element={<AgentSettingsPage />} />
          <Route path="/c/:id" element={<div data-testid="chat-page" />} />
          <Route path="/" element={<div data-testid="home-page" />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { invalidate, resetQueries };
}

beforeEach(() => {
  vi.clearAllMocks();
  api.viewerId.mockReturnValue("me@example.com");
  // Where Factory is off, the board's settings route answers 404.
  api.readFactorySettings.mockRejectedValue(new ApiError("Not found", 404, "not_found"));
  api.getOmniAgentSpend.mockResolvedValue(spend());
  api.getWorkerHarness.mockResolvedValue(workerHarness());
  api.getOmniAgentSources.mockResolvedValue([]);
  api.getOmniAgentSlackApp.mockResolvedValue(slackApp({ can_add: false }));
  api.listOmniAgentSkills.mockResolvedValue([]);
  api.listOmniAgentStandingApprovals.mockResolvedValue([]);
  api.useHosts.mockReturnValue({ data: [], isPending: false });
  api.getOmniAgentThread.mockResolvedValue({ agent_id: "a1", conversation_id: null });
  api.useSession.mockReturnValue({ session: null, isLoading: false, error: null });
  api.useAgentLaunchDefaults.mockReturnValue({ data: undefined, pending: false });
  api.useProjectConfig.mockReturnValue({ data: {} });
  api.useAvailableAgents.mockReturnValue({ data: [] });
});

describe("AgentSettingsPage", () => {
  it("lists Omni's sources for its owner, with how to connect the rest", async () => {
    // The route takes the agent's id, which needn't be its project's.
    api.getOmniAgent.mockResolvedValue(agent({ name: "Omni", builtin: "omni", project_id: "p1" }));
    api.getOmniAgentSources.mockResolvedValue([
      {
        id: "github",
        name: "GitHub",
        looks_for: "open pull requests waiting on your review",
        connected: true,
        via: "your GitHub connection",
        how_to_connect: null,
      },
      {
        id: "slack",
        name: "Slack",
        looks_for: "messages that ask something of you",
        connected: false,
        via: null,
        how_to_connect: "Connect Slack in Settings › MCP.",
      },
    ]);
    renderPage();
    const github = await screen.findByTestId("agent-source-github");
    expect(github.textContent).toContain("Connected");
    expect(github.textContent).toContain(
      "Looks for open pull requests waiting on your review, through your GitHub connection.",
    );
    const slack = screen.getByTestId("agent-source-slack");
    expect(slack.textContent).toContain("Not connected");
    expect(slack.textContent).toContain("Connect Slack in Settings › MCP.");
    expect(api.getOmniAgentSources).toHaveBeenCalledWith("a1", expect.anything());
  });

  it("shows no sources on another agent's page, or to someone else on Omni's", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    renderPage();
    await screen.findByTestId("agent-settings-general");
    expect(screen.queryByTestId("agent-settings-sources")).toBeNull();
    cleanup();
    api.getOmniAgent.mockResolvedValue(agent({ name: "Omni", builtin: "omni", access: "manager" }));
    renderPage();
    await screen.findByTestId("agent-settings-general");
    expect(screen.queryByTestId("agent-settings-sources")).toBeNull();
    expect(api.getOmniAgentSources).not.toHaveBeenCalled();
  });

  it("renames the agent and refreshes the Agents list and projects", async () => {
    // The server keeps the rename, so the refetch after saving reads it back.
    let stored = agent();
    api.getOmniAgent.mockImplementation(async () => stored);
    api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) => {
      stored = { ...stored, ...patch };
      return stored;
    });
    const { invalidate } = renderPage();

    const nameField = await screen.findByLabelText("Name");
    fireEvent.change(nameField, { target: { value: "  Shipper " } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(api.updateOmniAgent).toHaveBeenCalled());
    expect(api.updateOmniAgent).toHaveBeenCalledWith("a1", {
      name: "Shipper",
    });
    await waitFor(() =>
      expect(screen.getByTestId("agent-settings-title")).toHaveTextContent("Shipper"),
    );
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["omni-agents"] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["projects"] });
  });

  it("shows the instructions' headings and bullets as formatted text, not raw Markdown", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.readFactorySettings.mockResolvedValue({
      enabled: true,
      mandate: "## Release notes\n- Put breaking changes first.",
    });
    renderPage();

    const instructions = await screen.findByTestId("agent-settings-mandate");
    expect(
      await within(instructions).findByRole("heading", { name: "Release notes" }),
    ).toBeInTheDocument();
    expect(within(instructions).getByRole("listitem")).toHaveTextContent(
      "Put breaking changes first.",
    );
    expect(instructions).not.toHaveTextContent("##");
  });

  it("shows owner, identity and an access button once the agent's board is on", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ identity: "team-bot" }));
    api.readFactorySettings.mockResolvedValue({ enabled: true, mandate: "Ship weekly." });
    renderPage();

    expect(await screen.findByText("Team Bot")).toBeInTheDocument();
    expect(
      within(screen.getByTestId("agent-settings-people")).getByText("You"),
    ).toBeInTheDocument();
    expect(await screen.findByTestId("agent-settings-mandate")).toHaveTextContent("Ship weekly.");
    // Instructions are the board's mandate, edited through the mandate editor.
    expect(screen.queryByLabelText("Instructions")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Edit instructions" }));
    expect(screen.getByTestId("mandate-dialog")).toHaveTextContent("a1");
    // Share… opens the project's share form, as the row menu and the header do.
    fireEvent.click(screen.getByTestId("agent-settings-share"));
    expect(screen.getByTestId("share-dialog")).toHaveTextContent("a1");
    expect(screen.getByTestId("agent-settings-internals")).toHaveAttribute(
      "href",
      "/projects/Release%20helper?projectId=a1",
    );
  });

  it("shows the owner as You, even before the signed-in id resolves", async () => {
    api.viewerId.mockReturnValue(null);
    api.getOmniAgent.mockResolvedValue(agent({ owner: "local", identity: "local" }));
    renderPage();

    const people = await screen.findByTestId("agent-settings-people");
    expect(within(people).getAllByText("You")).toHaveLength(1);
    expect(people).not.toHaveTextContent("local");
  });

  it.each([null, "me@example.com"])(
    "shows only Owner while the agent runs as its owner (identity %s)",
    async (identity) => {
      api.getOmniAgent.mockResolvedValue(agent({ identity }));
      renderPage();

      const people = await screen.findByTestId("agent-settings-people");
      expect(within(people).getByText("Owner")).toBeInTheDocument();
      expect(people).not.toHaveTextContent("Runs as");
    },
  );

  it("keeps Transfer in Manage beside Delete agent, with phone-sized buttons", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    renderPage();

    const manage = await screen.findByTestId("agent-settings-manage");
    const transfer = within(manage).getByTestId("agent-transfer-open");
    expect(transfer).toHaveClass("max-md:h-11");
    expect(within(manage).getByTestId("agent-settings-delete")).toHaveClass("max-md:h-11");
    expect(screen.getByTestId("agent-settings-people")).not.toHaveTextContent("Transfer");
  });

  it("shows a pending transfer's recipient Run as me under Manage, though they can't edit", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({
        owner: "ann.lee@example.com",
        identity: "ann.lee@example.com",
        access: "viewer",
        transfer: { to: "me@example.com", by: "ann.lee@example.com", at: 1 },
      }),
    );
    renderPage();

    const manage = await screen.findByTestId("agent-settings-manage");
    expect(within(manage).getByTestId("agent-transfer-accept")).toHaveClass("max-md:h-11");
    expect(within(manage).queryByTestId("agent-settings-delete")).not.toBeInTheDocument();
    expect(within(manage).queryByTestId("agent-settings-internals")).not.toBeInTheDocument();
  });

  it("keeps a past transfer as history in People for a Viewer, with no Manage group", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({
        owner: "bob.ray@example.com",
        identity: "bob.ray@example.com",
        access: "viewer",
        transfers: [
          {
            from: "ann.lee@example.com",
            to: "bob.ray@example.com",
            by: "ann.lee@example.com",
            at: 1,
            identity_set_at: 2,
          },
        ],
      }),
    );
    renderPage();

    const people = await screen.findByTestId("agent-settings-people");
    expect(within(people).getByTestId("agent-transfer-history")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-manage")).not.toBeInTheDocument();
  });

  it("puts the workers' harness in the Model group, with no Advanced section left", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    renderPage();

    const group = await screen.findByTestId("agent-settings-model");
    expect(
      await within(group).findByRole("combobox", { name: "Worker harness" }),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-advanced")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Advanced" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-workers")).not.toBeInTheDocument();
  });

  it("shows another person by name to a Manager, and the signed-in one as You", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ owner: "ann.lee@example.com", identity: "me@example.com", access: "manager" }),
    );
    renderPage();

    const people = await screen.findByTestId("agent-settings-people");
    const owner = within(people).getByText("Ann Lee");
    expect(owner).toHaveAttribute("title", "ann.lee@example.com");
    expect(people).not.toHaveTextContent("ann.lee@example.com");
    expect(within(people).getByText("You")).toBeInTheDocument();
  });

  it("edits instructions directly before the board is on", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.updateOmniAgent.mockResolvedValue(agent({ instructions: "Be thorough." }));
    renderPage();

    const field = await screen.findByLabelText("Instructions");
    fireEvent.change(field, { target: { value: "Be thorough." } });
    fireEvent.click(screen.getByRole("button", { name: "Save instructions" }));
    await waitFor(() =>
      expect(api.updateOmniAgent).toHaveBeenCalledWith("a1", { instructions: "Be thorough." }),
    );
  });

  it("is read-only for an Editor, with no access, internals or reset", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ access: "editor" }));
    api.readFactorySettings.mockResolvedValue({ enabled: true, mandate: "Ship weekly." });
    renderPage();

    expect(await screen.findByTestId("agent-settings-read-only")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeDisabled();
    const description = screen.getByLabelText("Description");
    expect(description).toBeDisabled();
    expect(description.tagName).toBe("TEXTAREA");
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
    await screen.findByTestId("agent-settings-mandate");
    expect(screen.queryByRole("button", { name: "Edit instructions" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-share")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-internals")).not.toBeInTheDocument();
  });

  it("lets a Manager change a shared agent and its access, as a Manager rather than its owner", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ owner: "ann.lee@example.com", identity: "ann.lee@example.com", access: "manager" }),
    );
    api.readFactorySettings.mockResolvedValue({ enabled: true, mandate: "Ship weekly." });
    renderPage();

    expect(await screen.findByLabelText("Name")).toBeEnabled();
    expect(screen.queryByTestId("agent-settings-read-only")).not.toBeInTheDocument();
    fireEvent.click(await screen.findByTestId("agent-settings-share"));
    expect(screen.getByTestId("share-dialog")).toHaveAttribute("data-access", "manager");
    // The owner is someone else, so neither row reads as the Manager's own.
    expect(screen.getByTestId("agent-settings-people")).not.toHaveTextContent("You");
  });

  it("is read-only for a Viewer", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ owner: "ann.lee@example.com", access: "viewer" }));
    api.readFactorySettings.mockResolvedValue({ enabled: true, mandate: "Ship weekly." });
    renderPage();

    expect(await screen.findByTestId("agent-settings-read-only")).toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeDisabled();
    await screen.findByTestId("agent-settings-mandate");
    expect(screen.queryByRole("button", { name: "Edit instructions" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-share")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /delete/i })).not.toBeInTheDocument();
  });

  it("deletes the agent for good after confirming, then leaves the page", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.purgeOmniAgent.mockResolvedValue(undefined);
    renderPage();

    fireEvent.click(await screen.findByTestId("agent-settings-delete"));
    const summary = await screen.findByTestId("delete-agent-summary");
    expect(summary.textContent).toContain("This cannot be undone.");
    fireEvent.click(screen.getByTestId("delete-agent-confirm"));
    await waitFor(() => expect(api.purgeOmniAgent).toHaveBeenCalledWith("a1"));
    expect(api.deleteOmniAgent).not.toHaveBeenCalled();
    expect(await screen.findByTestId("home-page")).toBeInTheDocument();
  });

  it("archives the agent, then leaves the page", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.deleteOmniAgent.mockResolvedValue(agent());
    renderPage();

    fireEvent.click(await screen.findByTestId("agent-settings-archive"));
    await waitFor(() => expect(api.deleteOmniAgent).toHaveBeenCalledWith("a1"));
    expect(api.purgeOmniAgent).not.toHaveBeenCalled();
    expect(await screen.findByTestId("home-page")).toBeInTheDocument();
  });

  it("lets a Manager archive but only the owner delete", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ owner: "alice@example.com", access: "manager", shared: true }),
    );
    renderPage();

    expect(await screen.findByTestId("agent-settings-archive")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-delete")).not.toBeInTheDocument();
  });

  it("gives Omni no sharing and Reset instead of Delete", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ id: "o1", project_id: "o1", name: "Omni", builtin: "omni", icon: "starfish" }),
    );
    api.readFactorySettings.mockResolvedValue({ enabled: true, mandate: "Custom." });
    api.resetOmni.mockResolvedValue(
      agent({ id: "o1", project_id: "o1", name: "Omni", builtin: "omni" }),
    );
    renderPage("o1");

    expect(await screen.findByText(/can't be shared/)).toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-share")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /delete/i })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Name")).toBeDisabled();
    fireEvent.click(screen.getByTestId("agent-settings-reset"));
    fireEvent.click(screen.getByRole("button", { name: "Reset Omni" }));
    await waitFor(() => expect(api.resetOmni).toHaveBeenCalledTimes(1));
    // Omni follows its board's mandate, so Reset restores that too.
    await waitFor(() => expect(api.updateMandate).toHaveBeenCalledWith("o1", "Be brief."));
  });

  it("changes the agent's icon from its settings and refreshes the Agents list", async () => {
    let stored = agent({ icon: "pip" });
    api.getOmniAgent.mockImplementation(async () => stored);
    api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) => {
      stored = { ...stored, ...patch };
      return stored;
    });
    const { invalidate } = renderPage();

    fireEvent.click(await screen.findByTestId("agent-settings-icon"));
    const palette = await screen.findByTestId("agent-settings-icon-palette");
    expect(within(palette).getByRole("button", { name: "pip" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    fireEvent.click(within(palette).getByRole("button", { name: "ducky" }));

    await waitFor(() => expect(api.updateOmniAgent).toHaveBeenCalledWith("a1", { icon: "ducky" }));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["omni-agents"] });
    await waitFor(() => expect(screen.queryByTestId("agent-settings-icon-palette")).toBeNull());
  });

  it("gives Omni no icon picker, since it keeps the starfish", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ id: "o1", project_id: "o1", name: "Omni", builtin: "omni", icon: "starfish" }),
    );
    renderPage("o1");
    await screen.findByLabelText("Description");
    expect(screen.queryByTestId("agent-settings-icon")).toBeNull();
  });

  it("shows the description once, in its field", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    renderPage();

    const field = await screen.findByLabelText("Description");
    expect(field).toHaveValue("ships releases");
    // A multi-line field that grows, so a long description reads in full.
    expect(field.tagName).toBe("TEXTAREA");
    expect(screen.getAllByText("ships releases")).toEqual([field]);
  });

  it("keeps the description to one line, and Enter saves it", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.updateOmniAgent.mockResolvedValue(agent({ description: "ships releases weekly" }));
    renderPage();

    const field = await screen.findByLabelText("Description");
    fireEvent.change(field, { target: { value: "ships releases\nweekly" } });
    expect(field).toHaveValue("ships releases weekly");
    fireEvent.keyDown(field, { key: "Enter" });
    await waitFor(() =>
      expect(api.updateOmniAgent).toHaveBeenCalledWith("a1", {
        description: "ships releases weekly",
      }),
    );
  });

  it("saves Omni's description without renaming it", async () => {
    const omni = agent({ id: "o1", project_id: "o1", name: "Omni", builtin: "omni" });
    api.getOmniAgent.mockResolvedValue(omni);
    api.updateOmniAgent.mockResolvedValue({ ...omni, description: "my right hand" });
    renderPage("o1");

    fireEvent.change(await screen.findByLabelText("Description"), {
      target: { value: "my right hand" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(api.updateOmniAgent).toHaveBeenCalledWith("o1", { description: "my right hand" }),
    );
  });

  it("offers no instructions editor until it knows whether the board is on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      api.getOmniAgent.mockResolvedValue(agent());
      api.readFactorySettings.mockRejectedValue(new ApiError("down", 503, null));
      renderPage();

      // A 503 is retried first, so the error shows only once the retries run out.
      await vi.advanceTimersByTimeAsync(60_000);
      expect(await screen.findByTestId("agent-settings-mandate-error")).toBeInTheDocument();
      expect(api.readFactorySettings.mock.calls.length).toBeGreaterThan(1);
      expect(screen.queryByLabelText("Instructions")).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps unsaved typing when the agent changes elsewhere", async () => {
    let stored = agent();
    api.getOmniAgent.mockImplementation(async () => stored);
    renderPage();

    const descriptionField = await screen.findByLabelText("Description");
    fireEvent.change(descriptionField, { target: { value: "typing here" } });
    stored = { ...stored, name: "Renamed in chat", description: "changed in chat" };
    fireEvent.focus(window);
    window.dispatchEvent(new Event("visibilitychange"));
    await waitFor(() => expect(screen.getByLabelText("Name")).toHaveValue("Renamed in chat"));
    expect(descriptionField).toHaveValue("typing here");
  });

  it("goes back to the agent's thread", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.getOmniAgentThread.mockResolvedValue({ agent_id: "a1", conversation_id: "conv1" });
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: /Back to chat/ }));
    expect(await screen.findByTestId("chat-page")).toBeInTheDocument();
  });

  it("says an agent that isn't there wasn't found, after asking once", async () => {
    api.getOmniAgent.mockRejectedValue(new ApiError("Agent not found", 404, "not_found"));
    // The app's own retry pacing, minus the wait: only the page's retry rule stops a repeat.
    renderPage("agent_gone", "", { retryDelay: 0 });

    expect(await screen.findByRole("heading", { name: "Agent not found" })).toBeInTheDocument();
    expect(screen.getByText("There's no agent at this link.")).toBeInTheDocument();
    expect(screen.queryByText(/agent_gone/)).toBeNull();
    expect(screen.queryByText("This agent isn't available to you.")).toBeNull();
    await new Promise((resolve) => {
      setTimeout(resolve, 50);
    });
    expect(api.getOmniAgent).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("link", { name: "Start a new chat" }));
    expect(await screen.findByTestId("home-page")).toBeInTheDocument();
  });

  it("says so when the agent isn't the viewer's to open", async () => {
    api.getOmniAgent.mockRejectedValue(new ApiError("Forbidden", 403, null));
    renderPage();
    expect(await screen.findByText("This agent isn't available to you.")).toBeInTheDocument();
    expect(api.getOmniAgent).toHaveBeenCalledTimes(1);
  });

  it("tries a transient failure again before offering Retry", async () => {
    api.getOmniAgent.mockRejectedValue(new ApiError("restarting", 503, null));
    renderPage("a1", "", { retryDelay: 0 });
    expect(await screen.findByText("Couldn't load this agent.")).toBeInTheDocument();
    expect(api.getOmniAgent).toHaveBeenCalledTimes(4);
  });

  it("shows this month's spend with no limit by default", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    renderPage();

    expect(await screen.findByTestId("agent-settings-spend")).toHaveTextContent("$312 this month");
    // The value says "this month", so the row's label doesn't repeat it.
    expect(screen.getByText("Spend")).toBeInTheDocument();
    expect(screen.queryByText("This month")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Monthly limit in dollars")).toHaveValue("");
    expect(screen.queryByTestId("agent-settings-limit-remove")).not.toBeInTheDocument();
  });

  it("sets a monthly limit in dollars and refreshes the spend", async () => {
    let stored = agent();
    api.getOmniAgent.mockImplementation(async () => stored);
    api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) => {
      stored = { ...stored, ...patch };
      return stored;
    });
    api.getOmniAgentSpend.mockImplementation(async () =>
      spend({ limit_micros: stored.monthly_limit_micros ?? null }),
    );
    const { invalidate } = renderPage();

    const field = await screen.findByLabelText("Monthly limit in dollars");
    fireEvent.change(field, { target: { value: "abc" } });
    expect(screen.getByText("Enter a dollar amount, like 500.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save limit" })).toBeDisabled();

    fireEvent.change(field, { target: { value: "$1,500.50" } });
    fireEvent.click(screen.getByRole("button", { name: "Save limit" }));

    await waitFor(() =>
      expect(api.updateOmniAgent).toHaveBeenCalledWith("a1", {
        monthly_limit_micros: 1_500_500_000,
      }),
    );
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["omni-agents", "a1", "spend"] });
    await waitFor(() =>
      expect(screen.getByTestId("agent-settings-spend")).toHaveTextContent(
        "$312 of $1,501 this month",
      ),
    );
  });

  it("removes the limit", async () => {
    let stored = agent({ monthly_limit_micros: 500_000_000 });
    api.getOmniAgent.mockImplementation(async () => stored);
    api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) => {
      stored = { ...stored, ...patch };
      return stored;
    });
    renderPage();

    expect(await screen.findByLabelText("Monthly limit in dollars")).toHaveValue("500");
    fireEvent.click(screen.getByTestId("agent-settings-limit-remove"));

    await waitFor(() =>
      expect(api.updateOmniAgent).toHaveBeenCalledWith("a1", { monthly_limit_micros: null }),
    );
    await waitFor(() => expect(screen.getByLabelText("Monthly limit in dollars")).toHaveValue(""));
    expect(screen.queryByTestId("agent-settings-limit-remove")).not.toBeInTheDocument();
  });

  it("shows an Editor neither the limit nor the spend, and no way to change it", async () => {
    // The server leaves the limit out for anyone below Manager.
    api.getOmniAgent.mockResolvedValue(agent({ access: "editor" }));
    renderPage();

    expect(await screen.findByTestId("agent-settings-limit")).toHaveTextContent(
      "Only the owner and Managers see the limit.",
    );
    expect(screen.queryByLabelText("Monthly limit in dollars")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-spend")).not.toBeInTheDocument();
    expect(api.getOmniAgentSpend).not.toHaveBeenCalled();
  });

  it("says at the limit that new work is paused and what raising it does", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ monthly_limit_micros: 1_000_000 }));
    api.getOmniAgentSpend.mockResolvedValue(
      spend({ spent_micros: 1_200_000, limit_micros: 1_000_000, over_limit: true }),
    );
    renderPage();

    const note = await screen.findByTestId("agent-settings-at-limit");
    expect(note).toHaveTextContent("new work is paused");
    expect(note).toHaveTextContent("Chat still answers");
    expect(note).toHaveTextContent("Raising or removing the limit resumes the paused tasks");
    expect(screen.queryByTestId("agent-settings-near-limit")).not.toBeInTheDocument();
  });

  it("warns past 80% of the limit, and says nothing below it", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ monthly_limit_micros: 1_000_000 }));
    api.getOmniAgentSpend.mockResolvedValue(
      spend({ spent_micros: 800_000, limit_micros: 1_000_000 }),
    );
    renderPage();
    expect(await screen.findByTestId("agent-settings-near-limit")).toHaveTextContent(
      "Over 80% of the limit is used",
    );
    expect(screen.queryByTestId("agent-settings-at-limit")).not.toBeInTheDocument();
    cleanup();

    api.getOmniAgentSpend.mockResolvedValue(
      spend({ spent_micros: 799_999, limit_micros: 1_000_000 }),
    );
    renderPage();
    expect(await screen.findByTestId("agent-settings-spend")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-near-limit")).not.toBeInTheDocument();
  });

  it("says spend shows after the first chat, without naming the board", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.getOmniAgentSpend.mockResolvedValue(spend({ tracked: false, spent_micros: 0 }));
    renderPage();

    const spent = await screen.findByTestId("agent-settings-spend");
    expect(spent).toHaveTextContent("Nothing yet");
    expect(spent).toHaveTextContent("Spend shows after the agent's first chat or task.");
    expect(spent).not.toHaveTextContent(/board/i);
  });
  it("lets a Manager pick the workers' harness from those on the agent's host", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ owner: "ann.lee@example.com", identity: "ann.lee@example.com", access: "manager" }),
    );
    // The server keeps the choice, so the refetch after saving reads it back.
    let stored = workerHarness();
    api.getWorkerHarness.mockImplementation(async () => stored);
    api.setWorkerHarness.mockImplementation(async (_id: string, harness: string) => {
      stored = workerHarness(harness);
      return stored;
    });
    const { invalidate } = renderPage();

    const trigger = await screen.findByRole("combobox", {
      name: "Worker harness",
    });
    // The default reads as the harness it is, by its product name.
    await waitFor(() => expect(trigger).toHaveTextContent("Claude Code"));
    expect(trigger).not.toHaveTextContent("Default");
    fireEvent.click(trigger);
    // A harness the host doesn't have isn't offered.
    expect(screen.queryByRole("option", { name: "Pi" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("option", { name: "Codex" }));

    await waitFor(() => expect(api.setWorkerHarness).toHaveBeenCalledWith("a1", "codex-native"));
    await waitFor(() =>
      expect(screen.getByRole("combobox", { name: "Worker harness" })).toHaveTextContent("Codex"),
    );
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["omni-agents"] });
  });

  it("shows a refused harness change", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.setWorkerHarness.mockRejectedValue(new Error("Codex isn't set up on this agent's host"));
    renderPage();

    const trigger = await screen.findByRole("combobox", {
      name: "Worker harness",
    });
    await waitFor(() => expect(trigger).toHaveTextContent("Claude Code"));
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole("option", { name: "Codex" }));

    expect(await screen.findByText("Codex isn't set up on this agent's host")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Worker harness" })).toHaveTextContent(
      "Claude Code",
    );
  });

  it("shows an Editor the workers' harness read-only", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ access: "editor" }));
    api.getWorkerHarness.mockResolvedValue(
      workerHarness("codex-native", {
        options: [
          { harness: "claude-native", name: "Claude", ready: null },
          { harness: "codex-native", name: "Codex", ready: null },
        ],
      }),
    );
    renderPage();

    expect(await screen.findByTestId("agent-settings-harness")).toHaveTextContent("Codex");
    expect(screen.queryByRole("combobox", { name: "Worker harness" })).not.toBeInTheDocument();
    expect(api.setWorkerHarness).not.toHaveBeenCalled();
  });
  it("reads the saved harness from the agent where the setting's route is off", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.getWorkerHarness.mockRejectedValue(new ApiError("Not found", 404, "not_found"));
    renderPage();

    expect(await screen.findByTestId("agent-settings-harness")).toHaveTextContent("Claude Code");
    expect(screen.queryByRole("combobox", { name: "Worker harness" })).not.toBeInTheDocument();
  });

  describe("Slack", () => {
    it("lets a Manager add the agent to Slack, then shows it waiting for an admin", async () => {
      api.getOmniAgent.mockResolvedValue(agent({ access: "manager" }));
      api.getOmniAgentSlackApp.mockResolvedValue(slackApp());
      api.addOmniAgentToSlack.mockResolvedValue(
        slackApp({
          state: "waiting",
          handle: "release-helper",
          install_url: "https://slack.example/install",
        }),
      );
      renderPage();

      const group = await screen.findByTestId("agent-settings-slack");
      fireEvent.click(within(group).getByRole("button", { name: "Add to Slack" }));
      expect(api.addOmniAgentToSlack).toHaveBeenCalledWith("a1");
      expect(
        await within(group).findByText("Waiting for a Slack admin to approve"),
      ).toBeInTheDocument();
      const link = within(group).getByRole("link", { name: "install link" });
      expect(link).toHaveAttribute("href", "https://slack.example/install");
      expect(link).toHaveAttribute("rel", "noopener noreferrer");
    });

    it("lets a Manager start over on an app still waiting for an admin", async () => {
      api.getOmniAgent.mockResolvedValue(agent({ access: "manager" }));
      api.getOmniAgentSlackApp.mockResolvedValue(
        slackApp({ state: "waiting", install_url: "https://slack.example/install" }),
      );
      api.removeOmniAgentFromSlack.mockResolvedValue(slackApp());
      renderPage();

      const group = await screen.findByTestId("agent-settings-slack");
      fireEvent.click(await within(group).findByRole("button", { name: "Start over" }));
      expect(api.removeOmniAgentFromSlack).toHaveBeenCalledWith("a1");
      expect(
        await within(group).findByRole("button", { name: "Add to Slack" }),
      ).toBeInTheDocument();
    });

    it("shows the agent's handle once it's installed", async () => {
      api.getOmniAgent.mockResolvedValue(agent({ access: "viewer" }));
      api.getOmniAgentSlackApp.mockResolvedValue(
        slackApp({ state: "installed", handle: "release-helper", team: "Example", can_add: false }),
      );
      renderPage();

      const status = await screen.findByTestId("agent-settings-slack-status");
      expect(status).toHaveTextContent("In Slack as @release-helper · Example");
      expect(screen.queryByRole("button", { name: "Add to Slack" })).not.toBeInTheDocument();
    });

    it("hides Slack from people who can't add it before it exists", async () => {
      api.getOmniAgent.mockResolvedValue(agent({ access: "editor" }));
      renderPage();

      await screen.findByTestId("agent-settings-model");
      expect(screen.queryByTestId("agent-settings-slack")).not.toBeInTheDocument();
    });

    it("hides Slack on a server that can't make Slack apps, even from a Manager", async () => {
      api.getOmniAgent.mockResolvedValue(agent());
      api.getOmniAgentSlackApp.mockResolvedValue(
        slackApp({ available: false, unavailable_reason: "No secret store" }),
      );
      renderPage();

      await screen.findByTestId("agent-settings-model");
      await waitFor(() => expect(api.getOmniAgentSlackApp).toHaveBeenCalled());
      expect(screen.queryByTestId("agent-settings-slack")).not.toBeInTheDocument();
      expect(screen.queryByText("Not set up on this server.")).not.toBeInTheDocument();
    });

    it("keeps an installed app on a server that can no longer make Slack apps", async () => {
      api.getOmniAgent.mockResolvedValue(agent());
      api.getOmniAgentSlackApp.mockResolvedValue(
        slackApp({
          state: "installed",
          handle: "release-helper",
          team: "Example",
          available: false,
        }),
      );
      renderPage();

      const group = await screen.findByTestId("agent-settings-slack");
      expect(group).toHaveTextContent("release-helper");
    });

    it("says when an install didn't finish", async () => {
      api.getOmniAgent.mockResolvedValue(agent());
      api.getOmniAgentSlackApp.mockResolvedValue(slackApp());
      renderPage("a1", "?slack=failed");

      const group = await screen.findByTestId("agent-settings-slack");
      expect(within(group).getByRole("alert")).toHaveTextContent("didn't finish");
    });

    it("shows why adding failed", async () => {
      api.getOmniAgent.mockResolvedValue(agent());
      api.getOmniAgentSlackApp.mockResolvedValue(slackApp());
      api.addOmniAgentToSlack.mockRejectedValue(new Error("Slack refused: invalid_auth"));
      renderPage();

      const group = await screen.findByTestId("agent-settings-slack");
      fireEvent.click(within(group).getByRole("button", { name: "Add to Slack" }));
      expect(await within(group).findByRole("alert")).toHaveTextContent("invalid_auth");
    });
  });
});

function skill(overrides: Partial<OmniAgentSkill> = {}): OmniAgentSkill {
  return {
    name: "review-migrations",
    description: "Checks schema migrations before they ship.",
    updated_at: 1_767_000_000,
    ...overrides,
  };
}

function skillDetail(overrides: Partial<OmniAgentSkillDetail> = {}): OmniAgentSkillDetail {
  return {
    ...skill(),
    instructions: "Read the migration. Check the lock time.",
    files: { "checklist.md": "- lock time" },
    ...overrides,
  };
}

describe("AgentSettingsPage model", () => {
  const studio = {
    host_id: "h-studio",
    name: "Studio Mac",
    owner: "me@example.com",
    status: "online",
  };

  it("shows the default model and effort a Manager can change, then the host", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ model: "sonnet", effort: "low", host_id: "h-studio" }),
    );
    api.useHosts.mockReturnValue({ data: [studio], isPending: false });
    renderPage();

    const group = await screen.findByTestId("agent-settings-model");
    expect(within(group).getByTestId("agent-settings-host")).toHaveTextContent("Studio Mac");
    expect(within(group).getByRole("combobox", { name: "Default model" })).toHaveTextContent(
      "Sonnet",
    );
    expect(within(group).getByRole("combobox", { name: "Default effort" })).toHaveTextContent(
      "Low",
    );
    // The editable rows come first.
    const labels = Array.from(group.querySelectorAll(".w-32")).map((label) => label.textContent);
    expect(labels).toEqual(["Default model", "Default effort", "Worker harness", "Chat host"]);
    expect(within(group).getByTestId("agent-settings-model-helper")).toHaveTextContent(
      /^Running chats keep their model\.$/,
    );
  });

  it("shows what Default resolves to, the same pick a new chat starts on", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ host_id: "h-studio" }));
    api.useHosts.mockReturnValue({ data: [studio], isPending: false });
    api.useAgentLaunchDefaults.mockReturnValue({
      data: { model: "opus", effort: "medium" },
      pending: false,
    });
    renderPage();

    const modelTrigger = await screen.findByRole("combobox", { name: "Default model" });
    expect(modelTrigger).toHaveTextContent("Default · Opus");
    expect(screen.getByRole("combobox", { name: "Default effort" })).toHaveTextContent(
      "Default · Medium",
    );
    expect(api.useAgentLaunchDefaults).toHaveBeenCalledWith("h-studio", "claude-native", "a1");
    // The choice itself is still plain Default.
    fireEvent.click(modelTrigger);
    expect(screen.getByRole("option", { name: "Default" })).toBeInTheDocument();
  });

  it("resolves Default on the harness the agent's chat starts on, not the workers'", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ host_id: "h-studio", worker_harness: "claude-native" }),
    );
    api.useHosts.mockReturnValue({ data: [studio], isPending: false });
    api.useProjectConfig.mockReturnValue({ data: { agent_id: "agent-codex" } });
    api.useAvailableAgents.mockReturnValue({
      data: [{ id: "agent-codex", name: "codex", harness: "codex-native", skills: [] }],
    });
    renderPage();

    await screen.findByRole("combobox", { name: "Default model" });
    expect(api.useAgentLaunchDefaults).toHaveBeenLastCalledWith("h-studio", "codex-native", "a1");
  });

  it("drops the resolved Default before showing a reset, so it never names the old model", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ model: "sonnet" }));
    const order: string[] = [];
    api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) =>
      agent({ ...patch }),
    );
    const { invalidate, resetQueries } = renderPage();
    resetQueries.mockImplementation(async () => {
      order.push("reset");
    });
    invalidate.mockImplementation(async (filters) => {
      order.push(JSON.stringify(filters?.queryKey));
    });

    fireEvent.click(await screen.findByRole("combobox", { name: "Default model" }));
    fireEvent.click(screen.getByRole("option", { name: "Default" }));
    await waitFor(() => expect(api.updateOmniAgent).toHaveBeenCalledWith("a1", { model: null }));
    await waitFor(() =>
      expect(resetQueries).toHaveBeenCalledWith({ queryKey: ["agent-launch-defaults"] }),
    );
    expect(order[0]).toBe("reset");
  });

  it("shows Default bare when the host can't resolve it", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    renderPage();

    const modelTrigger = await screen.findByRole("combobox", { name: "Default model" });
    expect(modelTrigger).toHaveTextContent(/^Default$/);
    expect(screen.getByRole("combobox", { name: "Default effort" })).toHaveTextContent(/^Default$/);
  });

  it("shows the host the agent's chat runs on, with the header badge's dot and icon", async () => {
    // The board saves no host, yet its chat and runs have been on one all along.
    api.getOmniAgent.mockResolvedValue(agent({ host_id: null }));
    api.getOmniAgentThread.mockResolvedValue({ agent_id: "a1", conversation_id: "conv1" });
    api.useSession.mockImplementation((id: string | null) => ({
      session: id === "conv1" ? { id: "conv1", hostId: "h-studio" } : null,
      isLoading: false,
      error: null,
    }));
    api.useHosts.mockReturnValue({ data: [studio], isPending: false });
    renderPage();

    const host = await screen.findByTestId("agent-settings-host");
    await waitFor(() => expect(host).toHaveTextContent("Studio Mac"));
    expect(host).not.toHaveTextContent("Not set");
    expect(within(host).getByTestId("agent-settings-host-status")).toHaveAttribute(
      "data-status",
      "online",
    );
    expect(within(host).getByTestId("agent-settings-host-icon")).toBeInTheDocument();
    expect(api.getOmniAgentThread).toHaveBeenCalledWith("a1", { peek: true });
    // Its workers aren't tied to that host, so the helper says where they run.
    expect(screen.getByTestId("agent-settings-model-helper")).toHaveTextContent(
      "Running chats keep their model. New workers start on any online host.",
    );
  });

  it("says nothing of workers when the board saves a host of its own", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ host_id: "h-other" }));
    api.getOmniAgentThread.mockResolvedValue({ agent_id: "a1", conversation_id: "conv1" });
    api.useSession.mockReturnValue({
      session: { id: "conv1", hostId: "h-studio" },
      isLoading: false,
      error: null,
    });
    api.useHosts.mockReturnValue({
      data: [studio, { ...studio, host_id: "h-other", name: "Other" }],
      isPending: false,
    });
    renderPage();

    expect(await screen.findByTestId("agent-settings-host")).toHaveTextContent("Studio Mac");
    expect(screen.getByTestId("agent-settings-model-helper")).toHaveTextContent(
      /^Running chats keep their model\.$/,
    );
  });

  it("waits for the host list before naming a host, and keeps owner wording for others", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ host_id: "h-studio" }));
    api.useHosts.mockReturnValue({ data: undefined, isPending: true, isLoading: true });
    renderPage();
    const host = await screen.findByTestId("agent-settings-host");
    expect(host).toHaveTextContent("Loading…");
    expect(host).not.toHaveTextContent("The owner's host");
    cleanup();

    // The owner's own host that isn't listed reads by its id, as the header badge does.
    api.useHosts.mockReturnValue({ data: [], isPending: false, isLoading: false });
    renderPage();
    const owned = await screen.findByTestId("agent-settings-host");
    expect(owned).toHaveTextContent("h-studio");
    expect(owned).not.toHaveTextContent("The owner's host");
    cleanup();

    // A sandbox agent whose sandbox isn't listed still reads as a sandbox.
    api.getOmniAgent.mockResolvedValue(agent({ host_id: null, host_type: "managed" }));
    api.getOmniAgentThread.mockResolvedValue({ agent_id: "a1", conversation_id: "conv1" });
    api.useSession.mockReturnValue({
      session: { id: "conv1", hostId: "h-sandbox" },
      isLoading: false,
      error: null,
    });
    renderPage();
    const sandbox = await screen.findByTestId("agent-settings-host");
    await waitFor(() => expect(sandbox).toHaveTextContent("Sandbox"));
  });

  it("reads an offline chat host as offline", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ host_id: "h-studio" }));
    api.getOmniAgentThread.mockResolvedValue({ agent_id: "a1", conversation_id: "conv1" });
    api.useSession.mockReturnValue({
      session: { id: "conv1", hostId: "h-studio" },
      isLoading: false,
      error: null,
    });
    api.useHosts.mockReturnValue({ data: [{ ...studio, status: "offline" }], isPending: false });
    renderPage();

    const host = await screen.findByTestId("agent-settings-host");
    await waitFor(() =>
      expect(within(host).getByTestId("agent-settings-host-status")).toHaveAttribute(
        "data-status",
        "offline",
      ),
    );
    // Chat and workers share the board's host, so there's no second one to mention.
    expect(screen.getByTestId("agent-settings-model-helper")).toHaveTextContent(
      /^Running chats keep their model\.$/,
    );
  });

  it("saves a picked model and goes back to the default one", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ model: "sonnet" }));
    api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) =>
      agent({ ...patch }),
    );
    renderPage();

    const trigger = await screen.findByRole("combobox", { name: "Default model" });
    fireEvent.click(trigger);
    fireEvent.click(screen.getByRole("option", { name: "Opus" }));
    await waitFor(() => expect(api.updateOmniAgent).toHaveBeenCalledWith("a1", { model: "opus" }));

    fireEvent.click(screen.getByRole("combobox", { name: "Default model" }));
    fireEvent.click(screen.getByRole("option", { name: "Default" }));
    await waitFor(() =>
      expect(api.updateOmniAgent).toHaveBeenLastCalledWith("a1", { model: null }),
    );
  });

  it("drops the last start for the agent once a model is saved, so new chats use it", async () => {
    window.localStorage.setItem(
      "omnigent:project-launch-defaults",
      JSON.stringify({ a1: { agentId: "x", hostId: "h", workspace: "/w" } }),
    );
    api.getOmniAgent.mockResolvedValue(agent({ model: "sonnet" }));
    api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) =>
      agent({ ...patch }),
    );
    renderPage();

    fireEvent.click(await screen.findByRole("combobox", { name: "Default model" }));
    fireEvent.click(screen.getByRole("option", { name: "Opus" }));
    await waitFor(() =>
      expect(
        JSON.parse(window.localStorage.getItem("omnigent:project-launch-defaults") ?? "{}"),
      ).not.toHaveProperty("a1"),
    );
  });

  it("saves a picked effort, and the default", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ effort: "high" }));
    api.updateOmniAgent.mockImplementation(async (_id: string, patch: Partial<OmniAgent>) =>
      agent({ ...patch }),
    );
    renderPage();

    fireEvent.click(await screen.findByRole("combobox", { name: "Default effort" }));
    fireEvent.click(screen.getByRole("option", { name: "Low" }));
    await waitFor(() => expect(api.updateOmniAgent).toHaveBeenCalledWith("a1", { effort: "low" }));
  });

  it("names the host as the owner's when a Manager can't list it, and Not set without one", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ owner: "ann.lee@example.com", access: "manager", host_id: "h-ann" }),
    );
    renderPage();
    expect(await screen.findByTestId("agent-settings-host")).toHaveTextContent("The owner's host");
    cleanup();

    api.getOmniAgent.mockResolvedValue(agent({ host_id: null }));
    renderPage();
    const host = await screen.findByTestId("agent-settings-host");
    expect(host).toHaveTextContent("Not set");
    expect(within(host).queryByTestId("agent-settings-host-status")).not.toBeInTheDocument();
  });

  it("shows an Editor the model, effort and host read-only", async () => {
    api.getOmniAgent.mockResolvedValue(
      agent({ owner: "ann.lee@example.com", access: "editor", model: "opus", effort: "medium" }),
    );
    renderPage();

    expect(await screen.findByTestId("agent-settings-model-value")).toHaveTextContent("Opus");
    expect(screen.getByTestId("agent-settings-effort-value")).toHaveTextContent("Medium");
    expect(screen.queryByRole("combobox", { name: "Default model" })).not.toBeInTheDocument();
    expect(api.updateOmniAgent).not.toHaveBeenCalled();
  });
});

describe("AgentSettingsPage skills", () => {
  it("lists each skill by name and description", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.listOmniAgentSkills.mockResolvedValue([
      skill(),
      skill({ name: "triage-alerts", description: "Sorts pages by owner." }),
    ]);
    renderPage();

    const list = await screen.findByTestId("agent-settings-skills-list");
    expect(within(list).getByText("review-migrations")).toBeInTheDocument();
    expect(
      within(list).getByText("Checks schema migrations before they ship."),
    ).toBeInTheDocument();
    expect(within(list).getByText("triage-alerts")).toBeInTheDocument();
    expect(api.listOmniAgentSkills).toHaveBeenCalledWith("a1", expect.anything());
  });

  it("says no skills yet, with what the agent does about them", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    renderPage();

    expect(await screen.findByTestId("agent-settings-skills-empty")).toHaveTextContent(
      "No skills yet. The agent saves skills as it learns procedures.",
    );
  });

  it("lets an owner edit a skill's description and instructions, and leaves its files alone", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.listOmniAgentSkills.mockResolvedValue([skill()]);
    api.getOmniAgentSkill.mockResolvedValue(skillDetail());
    api.updateOmniAgentSkill.mockResolvedValue(skill({ description: "Checks lock times." }));
    renderPage();

    const row = await screen.findByTestId("agent-settings-skill-review-migrations");
    fireEvent.click(within(row).getByRole("button", { name: "Edit" }));
    const description = await screen.findByLabelText("Description of review-migrations");
    expect(description).toHaveValue("Checks schema migrations before they ship.");
    fireEvent.change(description, { target: { value: "  Checks lock times.  " } });
    fireEvent.click(screen.getByRole("button", { name: "Save skill" }));

    await waitFor(() =>
      expect(api.updateOmniAgentSkill).toHaveBeenCalledWith("a1", "review-migrations", {
        description: "Checks lock times.",
      }),
    );
    // Only the changed field goes out, so newer instructions and the files stay as saved.
    expect(api.updateOmniAgentSkill.mock.calls[0][2]).not.toHaveProperty("files");
    await waitFor(() => expect(api.listOmniAgentSkills).toHaveBeenCalledTimes(2));
  });

  it("says so when a skill deleted during the edit was saved again", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.listOmniAgentSkills.mockResolvedValue([skill()]);
    api.getOmniAgentSkill.mockResolvedValue(skillDetail());
    api.updateOmniAgentSkill.mockResolvedValue({ ...skill(), status: "created" });
    renderPage();

    const row = await screen.findByTestId("agent-settings-skill-review-migrations");
    fireEvent.click(within(row).getByRole("button", { name: "Edit" }));
    fireEvent.change(await screen.findByLabelText("Description of review-migrations"), {
      target: { value: "Checks lock times." },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save skill" }));

    expect(await within(row).findByRole("alert")).toHaveTextContent(
      "had been deleted while you edited it",
    );
  });

  it("lets a person leave the edit form when the skill can't be loaded", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.listOmniAgentSkills.mockResolvedValue([skill()]);
    api.getOmniAgentSkill.mockRejectedValue(new Error("Skill not found"));
    renderPage();

    const row = await screen.findByTestId("agent-settings-skill-review-migrations");
    fireEvent.click(within(row).getByRole("button", { name: "Edit" }));
    expect(await within(row).findByText("Couldn't load this skill.", {}, { timeout: 10_000 }));
    fireEvent.click(within(row).getByRole("button", { name: "Cancel" }));
    expect(within(row).getByRole("button", { name: "Edit" })).toBeVisible();
  }, 20_000);

  it("deletes a skill after confirming, then shows the empty state", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.listOmniAgentSkills.mockResolvedValueOnce([skill()]).mockResolvedValue([]);
    api.deleteOmniAgentSkill.mockResolvedValue(undefined);
    renderPage();

    const row = await screen.findByTestId("agent-settings-skill-review-migrations");
    fireEvent.click(within(row).getByRole("button", { name: "Delete" }));
    expect(within(row).getByText(/Delete the skill review-migrations/)).toBeInTheDocument();
    // Nothing is deleted until the confirmation.
    expect(api.deleteOmniAgentSkill).not.toHaveBeenCalled();
    fireEvent.click(within(row).getByRole("button", { name: "Delete skill" }));

    await waitFor(() =>
      expect(api.deleteOmniAgentSkill).toHaveBeenCalledWith("a1", "review-migrations"),
    );
    expect(await screen.findByTestId("agent-settings-skills-empty")).toBeInTheDocument();
  });

  it.each(["editor", "viewer"] as const)("shows a %s the skills read-only", async (access) => {
    api.getOmniAgent.mockResolvedValue(agent({ owner: "ann.lee@example.com", access }));
    api.listOmniAgentSkills.mockResolvedValue([skill()]);
    renderPage();

    const row = await screen.findByTestId("agent-settings-skill-review-migrations");
    expect(within(row).getByText("Checks schema migrations before they ship.")).toBeVisible();
    expect(within(row).queryByRole("button")).not.toBeInTheDocument();
  });
});
