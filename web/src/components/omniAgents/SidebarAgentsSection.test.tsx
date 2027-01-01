import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { SidebarAgentsSection } from "./SidebarAgentsSection";
import { NEW_AGENT_CHAT_PATH, type OmniAgent } from "@/lib/omniAgentsApi";

const serverInfoState = vi.hoisted(() => ({
  value: { factory_available: true } as { factory_available?: boolean } | "loading",
}));
vi.mock("@/lib/CapabilitiesContext", () => ({
  useServerInfo: () => serverInfoState.value,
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

const sessionStartMock = vi.hoisted(() => ({
  ready: false,
  create: vi.fn(),
}));
vi.mock("@/components/sessionStart/SessionStartFields", () => ({
  useSessionStart: () => sessionStartMock,
}));

const extrasMocks = vi.hoisted(() => ({
  deleteOmniAgent: vi.fn(),
}));
vi.mock("@/lib/omniAgentExtrasApi", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  ...extrasMocks,
}));

function makeAgent(overrides: Partial<OmniAgent> = {}): OmniAgent {
  return {
    object: "omni_agent",
    id: "agent-omni",
    project_id: "agent-omni",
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

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location-probe">{`${location.pathname}${location.search}`}</div>;
}

function renderSection(
  props: {
    initialEntry?: string;
    onNavigate?: () => void;
    workingAgentIds?: ReadonlySet<string>;
  } = {},
) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[props.initialEntry ?? "/"]}>
        <Routes>
          <Route
            path="*"
            element={
              <>
                <SidebarAgentsSection
                  onNavigate={props.onNavigate}
                  workingAgentIds={props.workingAgentIds}
                />
                <LocationProbe />
              </>
            }
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("SidebarAgentsSection", () => {
  beforeEach(() => {
    serverInfoState.value = { factory_available: true };
    apiMocks.listOmniAgents.mockReset();
    apiMocks.getOmniAgentThread.mockReset();
    apiMocks.updateOmniAgent.mockReset();
    extrasMocks.deleteOmniAgent.mockReset();
  });

  afterEach(() => {
    cleanup();
  });

  it("renders nothing when factory_available is false or loading", () => {
    serverInfoState.value = { factory_available: false };
    const { rerender } = renderSection();
    expect(screen.queryByTestId("sidebar-agents-section")).toBeNull();
    expect(apiMocks.listOmniAgents).not.toHaveBeenCalled();

    serverInfoState.value = "loading";
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <SidebarAgentsSection />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(screen.queryByTestId("sidebar-agents-section")).toBeNull();
  });

  it("lists persistent agents, hides warm/deleted ones, and marks working and touch targets", async () => {
    apiMocks.listOmniAgents.mockResolvedValue([
      makeAgent({ id: "omni", name: "Omni", builtin: "omni", icon: "starfish" }),
      makeAgent({ id: "researcher", name: "Researcher", builtin: null, icon: "" }),
      makeAgent({ id: "warm-1", name: "Draft", builtin: null, warm: true }),
      makeAgent({ id: "archived-1", name: "Old", builtin: null, deleted_at: 1234 }),
    ]);

    renderSection({
      initialEntry: "/?agent=researcher&project=Researcher",
      workingAgentIds: new Set(["omni"]),
    });

    const omniButton = await screen.findByTestId("sidebar-agent-omni");
    const researcherButton = screen.getByTestId("sidebar-agent-researcher");
    const newAgentButton = screen.getByTestId("sidebar-new-agent-button");

    expect(omniButton.className).toContain("mobile-touch-target");
    expect(omniButton.className).toContain("min-h-[44px]");
    expect(newAgentButton.className).toContain("mobile-touch-target");
    expect(newAgentButton.className).toContain("min-h-[44px]");

    expect(screen.getByTestId("sidebar-agent-working-omni")).toBeInTheDocument();
    expect(screen.queryByTestId("sidebar-agent-working-researcher")).toBeNull();
    expect(researcherButton).toHaveAttribute("aria-current", "page");
    expect(screen.queryByTestId("sidebar-agent-warm-1")).toBeNull();
    expect(screen.queryByTestId("sidebar-agent-archived-1")).toBeNull();
  });

  it("resumes an existing agent thread on click and calls onNavigate", async () => {
    const onNavigate = vi.fn();
    apiMocks.listOmniAgents.mockResolvedValue([makeAgent({ id: "omni", name: "Omni" })]);
    apiMocks.getOmniAgentThread.mockResolvedValue({
      agent_id: "omni",
      conversation_id: "conv-omni-1",
    });

    renderSection({ onNavigate });
    fireEvent.click(await screen.findByTestId("sidebar-agent-omni"));

    await waitFor(() => {
      expect(screen.getByTestId("location-probe").textContent).toBe("/c/conv-omni-1");
    });
    expect(apiMocks.getOmniAgentThread).toHaveBeenCalledWith("omni");
    expect(onNavigate).toHaveBeenCalledTimes(1);
  });

  it("navigates to agent landing when the agent has no thread yet", async () => {
    const onNavigate = vi.fn();
    apiMocks.listOmniAgents.mockResolvedValue([
      makeAgent({ id: "agent-2", name: "Release Bot", builtin: null }),
    ]);
    apiMocks.getOmniAgentThread.mockResolvedValue({
      agent_id: "agent-2",
      conversation_id: null,
    });

    renderSection({ onNavigate });
    fireEvent.click(await screen.findByTestId("sidebar-agent-agent-2"));

    await waitFor(() => {
      expect(screen.getByTestId("location-probe").textContent).toBe(
        "/?agent=agent-2&project=Release%20Bot",
      );
    });
    expect(onNavigate).toHaveBeenCalledTimes(1);
  });

  it("auto-starts and claims a host-bound session when selecting Omni with no existing thread", async () => {
    sessionStartMock.ready = true;
    sessionStartMock.create.mockResolvedValue({ session: { id: "sess-omni-1" }, prompt: null });
    apiMocks.listOmniAgents.mockResolvedValue([
      makeAgent({ id: "agent-omni", name: "Omni", builtin: "omni" }),
    ]);
    apiMocks.getOmniAgentThread.mockResolvedValue({
      agent_id: "agent-omni",
      conversation_id: null,
    });
    apiMocks.claimOmniAgentThread.mockResolvedValue({
      agent_id: "agent-omni",
      conversation_id: "sess-omni-1",
      claimed: true,
    });

    renderSection();
    fireEvent.click(await screen.findByTestId("sidebar-agent-agent-omni"));

    await waitFor(() => {
      expect(sessionStartMock.create).toHaveBeenCalledWith({
        projectId: "agent-omni",
        title: "Omni",
        text: "",
      });
    });
    await waitFor(() => {
      expect(apiMocks.claimOmniAgentThread).toHaveBeenCalledWith("agent-omni", "sess-omni-1");
      expect(screen.getByTestId("location-probe").textContent).toBe("/c/sess-omni-1");
    });
    sessionStartMock.ready = false;
    sessionStartMock.create.mockReset();
  });

  it("navigates to zero-form new-agent landing when clicking New agent", async () => {
    const onNavigate = vi.fn();
    apiMocks.listOmniAgents.mockResolvedValue([]);

    renderSection({ onNavigate });
    fireEvent.click(await screen.findByTestId("sidebar-new-agent-button"));

    await waitFor(() => {
      expect(screen.getByTestId("location-probe").textContent).toBe(NEW_AGENT_CHAT_PATH);
    });
    expect(onNavigate).toHaveBeenCalledTimes(1);
  });

  it("renames and deletes non-builtin agents via the agent API without showing actions on Omni", async () => {
    const customAgent = makeAgent({ id: "agent-custom", name: "Release Bot", builtin: null });
    apiMocks.listOmniAgents.mockResolvedValue([
      makeAgent({ id: "omni", name: "Omni", builtin: "omni", icon: "starfish" }),
      customAgent,
    ]);
    apiMocks.updateOmniAgent.mockResolvedValue({ ...customAgent, name: "Deploy Bot" });
    extrasMocks.deleteOmniAgent.mockResolvedValue({ id: "agent-custom", deleted: true });

    renderSection({ initialEntry: "/?agent=agent-custom&project=Release%20Bot" });
    await screen.findByTestId("sidebar-agent-agent-custom");

    expect(screen.queryByTestId("sidebar-agent-actions-omni")).toBeNull();
    const actionsTrigger = screen.getByTestId("sidebar-agent-actions-agent-custom");

    // Rename flow via PATCH /v1/omni-agents/{id}
    fireEvent.pointerDown(actionsTrigger);
    fireEvent.click(actionsTrigger);
    fireEvent.click(await screen.findByTestId("sidebar-agent-rename-agent-custom"));

    const renameInput = await screen.findByTestId("rename-agent-input");
    fireEvent.change(renameInput, { target: { value: "Deploy Bot" } });
    fireEvent.click(screen.getByTestId("rename-agent-submit"));

    await waitFor(() => {
      expect(apiMocks.updateOmniAgent).toHaveBeenCalledWith("agent-custom", {
        name: "Deploy Bot",
      });
    });

    // Delete flow via DELETE /v1/omni-agents/{id}
    fireEvent.pointerDown(actionsTrigger);
    fireEvent.click(actionsTrigger);
    fireEvent.click(await screen.findByTestId("sidebar-agent-delete-agent-custom"));

    fireEvent.click(await screen.findByTestId("delete-agent-confirm"));

    await waitFor(() => {
      expect(extrasMocks.deleteOmniAgent).toHaveBeenCalledWith("agent-custom");
      expect(screen.getByTestId("location-probe").textContent).toBe("/");
    });
  });
});
