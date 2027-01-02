import { useEffect } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ErrorBanner } from "@/components/blocks/StatusBlocks";
import type { ChildSessionInfo } from "@/hooks/useChildSessions";
import { AgentWorkspaceHost } from "./AgentWorkspaceHost";
import {
  OMNI_AGENT_TASK_CHAT_LABEL,
  OMNI_AGENT_THREAD_LABEL,
  type OmniAgent,
} from "@/lib/omniAgentsApi";
import type { Session } from "@/lib/types";
import { resetTaskFocusForTesting } from "@/store/taskFocus";

const serverInfoState = vi.hoisted(() => ({
  value: { factory_available: true } as { factory_available?: boolean } | "loading",
}));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => serverInfoState.value,
}));

const sessionState = vi.hoisted(() => ({
  session: null as Session | null,
}));
vi.mock("@/hooks/useSession", () => ({
  useSession: () => ({ session: sessionState.session, isLoading: false, error: null }),
}));

const childSessionsState = vi.hoisted(() => ({
  children: [] as ChildSessionInfo[],
}));
vi.mock("@/hooks/useChildSessions", () => ({
  useChildSessions: () => ({
    children: childSessionsState.children,
    isLoading: false,
    error: null,
  }),
}));

const apiMocks = vi.hoisted(() => ({
  listOmniAgents: vi.fn(),
  getOmniAgentThread: vi.fn(),
  claimOmniAgentThread: vi.fn(),
  updateOmniAgent: vi.fn(),
}));
vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...apiMocks,
}));

const extrasMocks = vi.hoisted(() => ({
  getOmniAgentSpend: vi.fn(),
}));
vi.mock("@/lib/omniAgentExtrasApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...extrasMocks,
}));

const sessionStartMock = vi.hoisted(() => ({
  ready: true,
  hosts: [],
  agents: [],
  hostOnline: true,
  workspacePath: "/tmp",
  create: vi.fn(),
}));
vi.mock("@/components/sessionStart/SessionStartFields", () => ({
  useSessionStart: () => sessionStartMock,
}));

vi.mock("@/shell/agentTasks/AgentTasksPanel", () => ({
  AgentTasksPanel: ({ agentId, projectId }: { agentId: string; projectId: string }) => (
    <div data-testid="mock-agent-tasks-panel" data-agent={agentId} data-project={projectId}>
      Goals and Tasks
    </div>
  ),
}));

function makeAgent(overrides: Partial<OmniAgent> = {}): OmniAgent {
  return {
    object: "omni_agent",
    id: "agent-1",
    project_id: "agent-1",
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

function makeSession(overrides: Partial<Session> = {}): Session {
  return {
    id: "conv-1",
    agentId: "agent-1",
    agentName: "Omni",
    projectId: "agent-1",
    title: "Agent thread",
    status: "idle",
    createdAt: 1000,
    labels: {},
    ...overrides,
  } as unknown as Session;
}

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location-probe">{`${location.pathname}${location.search}`}</div>;
}

function renderHost(conversationId: string | undefined) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[conversationId ? `/c/${conversationId}` : "/"]}>
        <Routes>
          <Route
            path="*"
            element={
              <>
                <AgentWorkspaceHost conversationId={conversationId}>
                  <div data-testid="chat-outlet">Chat content</div>
                </AgentWorkspaceHost>
                <LocationProbe />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("AgentWorkspaceHost", () => {
  beforeEach(() => {
    resetTaskFocusForTesting();
    serverInfoState.value = { factory_available: true };
    sessionState.session = null;
    apiMocks.listOmniAgents.mockReset();
    apiMocks.getOmniAgentThread.mockReset();
    apiMocks.claimOmniAgentThread.mockReset();
    sessionStartMock.create.mockReset();
    apiMocks.listOmniAgents.mockResolvedValue([makeAgent()]);
  });

  afterEach(() => {
    cleanup();
  });

  it("renders children unchanged for non-agent conversations", () => {
    sessionState.session = makeSession({ labels: {} });
    renderHost("conv-plain");
    expect(screen.getByTestId("chat-outlet")).toBeInTheDocument();
    expect(screen.queryByTestId("agent-workspace-host")).toBeNull();
  });

  it("mounts AgentTasksPanel and collapse/expand controls for an agent main thread", async () => {
    sessionState.session = makeSession({
      id: "conv-thread",
      projectId: "agent-1",
      labels: { [OMNI_AGENT_THREAD_LABEL]: "agent-1" },
    });

    renderHost("conv-thread");

    expect(screen.getByTestId("agent-workspace-host")).toBeInTheDocument();
    expect(screen.getByTestId("mock-agent-tasks-panel")).toHaveAttribute("data-agent", "agent-1");
    expect(screen.queryByTestId("task-focus-tray")).toBeNull();

    const mobileBar = screen.getByTestId("agent-tasks-mobile-bar");
    expect(mobileBar.className).toContain("pt-20");

    const mobileTrigger = screen.getByTestId("agent-tasks-mobile-trigger");
    expect(mobileTrigger.className).toContain("mobile-touch-target");
    expect(mobileTrigger.className).toContain("min-h-[44px]");

    fireEvent.click(mobileTrigger);
    const closeButton = screen.getByRole("button", { name: "Close" });
    expect(closeButton.className).toContain("mobile-touch-target");
    expect(closeButton.className).toContain("min-h-[44px]");
    expect(closeButton.className).toContain("min-w-[44px]");
    fireEvent.click(closeButton);

    fireEvent.click(screen.getByTestId("agent-tasks-collapse"));
    expect(screen.queryByTestId("agent-workspace-panel")).toBeNull();

    fireEvent.click(screen.getByTestId("agent-tasks-expand"));
    expect(screen.getByTestId("agent-workspace-panel")).toBeInTheDocument();
  });

  it("mounts TaskFocusTray for a task chat and returns to the agent thread on Back", async () => {
    sessionState.session = makeSession({
      id: "conv-task",
      projectId: "agent-1",
      title: "Fix flaky deployment check",
      labels: { [OMNI_AGENT_TASK_CHAT_LABEL]: "ticket-42" },
    });
    apiMocks.getOmniAgentThread.mockResolvedValue({
      agent_id: "agent-1",
      conversation_id: "conv-main-thread",
    });

    renderHost("conv-task");

    const backButton = await screen.findByTestId("task-focus-back");
    await waitFor(() => {
      expect(backButton.textContent).toContain("Back to Omni");
    });

    fireEvent.click(backButton);
    await waitFor(() => {
      expect(screen.getByTestId("location-probe").textContent).toBe("/c/conv-main-thread");
    });
    expect(apiMocks.getOmniAgentThread).toHaveBeenCalledWith("agent-1");
  });

  it("does not remount children when session labels arrive asynchronously", () => {
    let mounts = 0;
    function MountCounter() {
      useEffect(() => {
        mounts += 1;
      }, []);
      return <div data-testid="mount-counter">child</div>;
    }

    sessionState.session = makeSession({ id: "conv-async", labels: {} });
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const makeTree = () => (
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/c/conv-async"]}>
          <AgentWorkspaceHost conversationId="conv-async">
            <MountCounter />
          </AgentWorkspaceHost>
        </MemoryRouter>
      </QueryClientProvider>
    );
    const { rerender } = render(makeTree());
    expect(mounts).toBe(1);
    expect(screen.queryByTestId("agent-workspace-host")).toBeNull();

    // Labels arrive after navigation: panel mounts, but child MUST NOT remount.
    sessionState.session = makeSession({
      id: "conv-async",
      projectId: "agent-1",
      labels: { [OMNI_AGENT_THREAD_LABEL]: "agent-1" },
    });
    rerender(makeTree());
    expect(screen.getByTestId("agent-workspace-host")).toBeInTheDocument();
    expect(mounts).toBe(1);
  });

  it("only renders NewAgentLandingView on the home route, never on /tasks or /c/:id", () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/tasks?new-agent=1"]}>
          <AgentWorkspaceHost conversationId={undefined}>
            <div data-testid="tasks-outlet">Automations</div>
          </AgentWorkspaceHost>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.getByTestId("tasks-outlet")).toBeInTheDocument();
    expect(screen.queryByTestId("new-agent-landing")).toBeNull();
  });

  it("renders AgentLandingView with agent avatar and starts thread using agent project_id without creating a duplicate project", async () => {
    apiMocks.getOmniAgentThread.mockResolvedValue({
      agent_id: "agent-1",
      conversation_id: null,
    });
    sessionStartMock.create.mockResolvedValue({
      session: { id: "conv-first" },
    });
    apiMocks.claimOmniAgentThread.mockResolvedValue({
      agent_id: "agent-1",
      conversation_id: "conv-first",
    });

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/?agent=agent-1&project=Omni"]}>
          <Routes>
            <Route
              path="*"
              element={
                <>
                  <AgentWorkspaceHost conversationId={undefined}>
                    <div data-testid="generic-project-landing">Start a new session in Omni</div>
                  </AgentWorkspaceHost>
                  <LocationProbe />
                </>
              }
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByTestId("agent-landing-view")).toBeInTheDocument();
    expect(screen.getByTestId("agent-landing-avatar")).toBeInTheDocument();
    expect(screen.queryByTestId("generic-project-landing")).toBeNull();

    const input = screen.getByPlaceholderText("Message Omni…");
    fireEvent.change(input, { target: { value: "Hello Omni" } });
    fireEvent.click(screen.getByTestId("agent-landing-submit"));

    await waitFor(() => {
      expect(sessionStartMock.create).toHaveBeenCalledWith({
        projectId: "agent-1",
        title: "Omni",
        text: "Hello Omni",
        sendsTextOnOpen: true,
      });
    });
    expect(apiMocks.claimOmniAgentThread).toHaveBeenCalledWith("agent-1", "conv-first");
    await waitFor(() => {
      expect(screen.getByTestId("location-probe")).toHaveTextContent("/c/conv-first");
    });
  });

  it("opens Agent Settings from desktop and mobile triggers and saves monthly_limit_micros", async () => {
    const agent = makeAgent({ id: "agent-1", name: "Omni", monthly_limit_micros: null });
    apiMocks.listOmniAgents.mockResolvedValue([agent]);
    apiMocks.updateOmniAgent.mockResolvedValue({ ...agent, monthly_limit_micros: 10_000 });
    extrasMocks.getOmniAgentSpend.mockResolvedValue({
      object: "omni_agent.spend",
      agent_id: "agent-1",
      unit: "micro_usd",
      month: "2027-01",
      tracked: true,
      spent_micros: 0,
      approximation_reasons: [],
      limit_micros: null,
      remaining_micros: null,
      over_limit: false,
      tasks: { status: "ready", days: 1, by_task: {} },
    });
    sessionState.session = makeSession({
      id: "conv-1",
      labels: { [OMNI_AGENT_THREAD_LABEL]: "agent-1" },
    });

    renderHost("conv-1");

    const mobileTrigger = await screen.findByTestId("agent-settings-mobile-trigger");
    expect(mobileTrigger.className).toContain("min-h-[44px]");
    expect(mobileTrigger.className).toContain("min-w-[44px]");

    fireEvent.click(screen.getByTestId("agent-settings-trigger"));
    const limitInput = await screen.findByTestId("agent-monthly-limit-input");
    fireEvent.change(limitInput, { target: { value: "0.01" } });
    fireEvent.click(screen.getByTestId("agent-settings-save"));

    await waitFor(() => {
      expect(apiMocks.updateOmniAgent).toHaveBeenCalledWith("agent-1", {
        monthly_limit_micros: 10_000,
      });
    });
  });

  it("shows a single budget-paused banner with Raise limit recovery action when over limit", async () => {
    const agent = makeAgent({ id: "agent-1", name: "Omni", monthly_limit_micros: 10_000 });
    apiMocks.listOmniAgents.mockResolvedValue([agent]);
    extrasMocks.getOmniAgentSpend.mockResolvedValue({
      object: "omni_agent.spend",
      agent_id: "agent-1",
      unit: "micro_usd",
      month: "2027-01",
      tracked: true,
      spent_micros: 4_280_000,
      approximation_reasons: [],
      limit_micros: 10_000,
      remaining_micros: 0,
      over_limit: true,
      tasks: { status: "ready", days: 1, by_task: {} },
    });
    sessionState.session = makeSession({
      id: "conv-1",
      labels: { [OMNI_AGENT_THREAD_LABEL]: "agent-1" },
    });

    renderHost("conv-1");

    const banners = await screen.findAllByTestId("agent-budget-paused-banner");
    expect(banners).toHaveLength(1);
    expect(banners[0].textContent).toContain("Monthly spend limit reached");
    expect(banners[0].textContent).toContain("$4.28 of $0.01 this month");

    fireEvent.click(screen.getByTestId("agent-budget-paused-raise-limit"));
    expect(await screen.findByTestId("agent-settings-dialog")).toBeInTheDocument();
  });

  it("suppresses the redundant 409 ErrorBanner inside the host while the amber budget banner is shown", async () => {
    const agent = makeAgent({ id: "agent-1", name: "Omni", monthly_limit_micros: 10_000 });
    apiMocks.listOmniAgents.mockResolvedValue([agent]);
    extrasMocks.getOmniAgentSpend.mockResolvedValue({
      object: "omni_agent.spend",
      agent_id: "agent-1",
      unit: "micro_usd",
      month: "2027-01",
      tracked: true,
      spent_micros: 20_000,
      approximation_reasons: [],
      limit_micros: 10_000,
      remaining_micros: 0,
      over_limit: true,
      tasks: { status: "ready", days: 1, by_task: {} },
    });
    sessionState.session = makeSession({
      id: "conv-1",
      labels: { [OMNI_AGENT_THREAD_LABEL]: "agent-1" },
    });

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/c/conv-1"]}>
          <AgentWorkspaceHost conversationId="conv-1">
            <ErrorBanner
              message="This agent reached its monthly spend limit ($0.02 / $0.01). Raise the limit in Agent settings or wait until next month, then retry."
              source=""
              code="monthly_spend_limit"
            />
          </AgentWorkspaceHost>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByTestId("agent-budget-paused-banner")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.queryByTestId("error-pill")).toBeNull();
    });
  });

  it("renders the mobile active-worker trigger in the phone bar when workers are active", async () => {
    const agent = makeAgent({ id: "agent-1", name: "Omni", monthly_limit_micros: null });
    apiMocks.listOmniAgents.mockResolvedValue([agent]);
    childSessionsState.children = [
      {
        id: "conv_worker_mobile",
        title: "Explore:a7f3c91e0b42d851f",
        task_summary: "Inspect mobile layout",
        tool: "Explore",
        session_name: "a7f3c91e0b42d851f",
        labels: {},
        created_at: null,
        updated_at: null,
        current_task_status: "in_progress",
        last_task_error: null,
        busy: true,
        last_message_preview: null,
        pending_elicitations_count: 0,
        routed_model: null,
      },
    ];
    sessionState.session = makeSession({
      id: "conv-1",
      labels: { [OMNI_AGENT_THREAD_LABEL]: "agent-1" },
    });

    try {
      renderHost("conv-1");
      const mobileTrigger = await screen.findByTestId("agent-subagent-mobile-trigger");
      expect(mobileTrigger).toHaveTextContent("1");
      expect(mobileTrigger).toHaveClass("min-h-[44px]", "min-w-[44px]");
      fireEvent.click(mobileTrigger);
      expect(
        screen.getByRole("link", { name: /Inspect mobile layout.*Working.*Explore/ }),
      ).toBeInTheDocument();
      expect(document.body.textContent ?? "").not.toContain("a7f3c91e0b42d851f");
    } finally {
      childSessionsState.children = [];
    }
  });
});
