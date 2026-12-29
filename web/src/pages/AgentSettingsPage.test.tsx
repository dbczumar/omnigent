import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type * as OmniAgentsApi from "@/lib/omniAgentsApi";
import type { OmniAgent } from "@/lib/omniAgentsApi";

const api = vi.hoisted(() => ({
  getOmniAgent: vi.fn(),
  updateOmniAgent: vi.fn(),
  resetOmni: vi.fn(),
  getOmniAgentThread: vi.fn(),
  readFactorySettings: vi.fn(),
}));

vi.mock("@/lib/omniAgentsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof OmniAgentsApi>()),
  getOmniAgent: api.getOmniAgent,
  updateOmniAgent: api.updateOmniAgent,
  resetOmni: api.resetOmni,
  getOmniAgentThread: api.getOmniAgentThread,
}));
vi.mock("@/projectHome/useFactoryProject", () => ({
  readFactorySettings: api.readFactorySettings,
}));
// The real dialogs have their own suites; here only that the page opens them matters.
vi.mock("@/projectHome/FactoryMandateDialog", () => ({
  FactoryMandateDialog: ({ projectId }: { projectId: string }) => (
    <div data-testid="mandate-dialog">{projectId}</div>
  ),
}));
vi.mock("@/projectHome/FactoryShareDialog", () => ({
  FactoryShareDialog: ({ projectId }: { projectId: string }) => (
    <div data-testid="share-dialog">{projectId}</div>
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
    icon: null,
    worker_harness: null,
    created_at: 0,
    updated_at: 0,
    ...overrides,
  };
}

function renderPage(id = "a1") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidate = vi.spyOn(queryClient, "invalidateQueries");
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/agents/${id}/settings`]}>
        <Routes>
          <Route path="/agents/:agentId/settings" element={<AgentSettingsPage />} />
          <Route path="/c/:id" element={<div data-testid="chat-page" />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { invalidate };
}

beforeEach(() => {
  vi.clearAllMocks();
  api.readFactorySettings.mockRejectedValue(new Error("Factory is off"));
});

describe("AgentSettingsPage", () => {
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
      description: "ships releases",
    });
    await waitFor(() =>
      expect(screen.getByTestId("agent-settings-title")).toHaveTextContent("Shipper"),
    );
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["omni-agents"] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["projects"] });
  });

  it("shows owner, identity and an access button once the agent's board is on", async () => {
    api.getOmniAgent.mockResolvedValue(agent({ identity: "team-bot" }));
    api.readFactorySettings.mockResolvedValue({ enabled: true, mandate: "Ship weekly." });
    renderPage();

    expect(await screen.findByText("team-bot")).toBeInTheDocument();
    expect(screen.getByText("me@example.com")).toBeInTheDocument();
    expect(await screen.findByTestId("agent-settings-mandate")).toHaveTextContent("Ship weekly.");
    // Instructions are the board's mandate, edited through the mandate editor.
    expect(screen.queryByLabelText("Instructions")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Edit instructions" }));
    expect(screen.getByTestId("mandate-dialog")).toHaveTextContent("a1");
    fireEvent.click(screen.getByTestId("agent-settings-access"));
    expect(screen.getByTestId("share-dialog")).toHaveTextContent("a1");
    expect(screen.getByTestId("agent-settings-internals")).toHaveAttribute(
      "href",
      "/projects/Release%20helper?projectId=a1",
    );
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
    expect(screen.queryByRole("button", { name: "Save" })).not.toBeInTheDocument();
    await screen.findByTestId("agent-settings-mandate");
    expect(screen.queryByRole("button", { name: "Edit instructions" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-access")).not.toBeInTheDocument();
    expect(screen.queryByTestId("agent-settings-internals")).not.toBeInTheDocument();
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
    expect(screen.queryByTestId("agent-settings-access")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /delete/i })).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("agent-settings-reset"));
    fireEvent.click(screen.getByRole("button", { name: "Reset Omni" }));
    await waitFor(() => expect(api.resetOmni).toHaveBeenCalledTimes(1));
  });

  it("goes back to the agent's thread", async () => {
    api.getOmniAgent.mockResolvedValue(agent());
    api.getOmniAgentThread.mockResolvedValue({ agent_id: "a1", conversation_id: "conv1" });
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: /Back to chat/ }));
    expect(await screen.findByTestId("chat-page")).toBeInTheDocument();
  });

  it("says so when the agent isn't available", async () => {
    api.getOmniAgent.mockRejectedValue(new Error("Agent not found"));
    renderPage();
    expect(await screen.findByText("This agent isn't available to you.")).toBeInTheDocument();
  });
});
