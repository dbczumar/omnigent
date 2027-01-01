import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const {
  mockNavigate,
  mockCreateOmniAgent,
  mockGetOmniAgentThread,
  mockClaimOmniAgentThread,
  mockSessionStart,
} = vi.hoisted(() => ({
  mockNavigate: vi.fn(),
  mockCreateOmniAgent: vi.fn(),
  mockGetOmniAgentThread: vi.fn(),
  mockClaimOmniAgentThread: vi.fn(),
  mockSessionStart: {
    ready: true,
    hostOnline: true,
    workspacePath: "/home/user",
    hosts: { isPending: false },
    agents: { isPending: false },
    create: vi.fn(),
  },
}));

vi.mock("@/lib/routing", () => ({
  useNavigate: () => mockNavigate,
}));

vi.mock("@/lib/omniAgentsApi", () => ({
  OMNI_AGENTS_QUERY_KEY: ["omni-agents"],
  createOmniAgent: mockCreateOmniAgent,
  getOmniAgentThread: mockGetOmniAgentThread,
  claimOmniAgentThread: mockClaimOmniAgentThread,
}));

vi.mock("@/components/sessionStart/SessionStartFields", () => ({
  useSessionStart: () => mockSessionStart,
}));

import { NewAgentLandingView } from "./NewAgentLandingView";

function renderView() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <NewAgentLandingView />
    </QueryClientProvider>,
  );
}

describe("NewAgentLandingView", () => {
  beforeEach(() => {
    mockNavigate.mockReset();
    mockCreateOmniAgent.mockReset();
    mockGetOmniAgentThread.mockReset();
    mockClaimOmniAgentThread.mockReset();
    mockSessionStart.ready = true;
    mockSessionStart.hostOnline = true;
    mockSessionStart.workspacePath = "/home/user";
    mockSessionStart.hosts = { isPending: false };
    mockSessionStart.agents = { isPending: false };
    mockSessionStart.create.mockReset();
  });

  it("renders zero-form greeting, starters, and single message input", () => {
    renderView();
    expect(screen.getByTestId("new-agent-landing")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "New agent" })).toBeInTheDocument();
    expect(screen.getByTestId("new-agent-prompt-input")).toBeInTheDocument();
    // Zero multi-field setup inputs (no name/model/repo text inputs).
    expect(screen.queryAllByRole("combobox")).toHaveLength(0);
  });

  it("creates a persistent agent, starts a bound session with initial prompt, and claims its thread", async () => {
    mockCreateOmniAgent.mockResolvedValue({ id: "ag-42", name: "PR Reviewer" });
    mockSessionStart.create.mockResolvedValue({
      session: { id: "sess-42" },
      prompt: "Review my open pull requests every morning",
    });
    mockClaimOmniAgentThread.mockResolvedValue({
      agent_id: "ag-42",
      conversation_id: "sess-42",
      claimed: true,
    });

    renderView();
    fireEvent.change(screen.getByTestId("new-agent-prompt-input"), {
      target: { value: "Review my open pull requests every morning" },
    });
    fireEvent.click(screen.getByTestId("new-agent-submit"));

    await waitFor(() => {
      expect(mockCreateOmniAgent).toHaveBeenCalledWith({
        instructions: "Review my open pull requests every morning",
      });
    });
    await waitFor(() => {
      expect(mockSessionStart.create).toHaveBeenCalledWith({
        projectId: "ag-42",
        title: "PR Reviewer",
        text: "Review my open pull requests every morning",
        sendsTextOnOpen: true,
      });
    });
    await waitFor(() => {
      expect(mockClaimOmniAgentThread).toHaveBeenCalledWith("ag-42", "sess-42");
    });
    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith("/c/sess-42");
    });
  });

  it("falls back to agent landing route when no host/sandbox is ready and thread is not ready yet", async () => {
    mockSessionStart.ready = false;
    mockSessionStart.hostOnline = false;
    mockSessionStart.workspacePath = null;
    mockCreateOmniAgent.mockResolvedValue({ id: "ag-7", name: "On-Call" });
    mockGetOmniAgentThread.mockRejectedValue(new Error("warming"));

    renderView();
    fireEvent.click(screen.getByRole("button", { name: /Catch me up/i }));

    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith("/?agent=ag-7&project=On-Call");
    });
  });

  it("disables submit while hosts or agents are still loading", () => {
    mockSessionStart.ready = false;
    mockSessionStart.hosts = { isPending: true };

    renderView();
    fireEvent.change(screen.getByTestId("new-agent-prompt-input"), {
      target: { value: "Review PRs" },
    });
    expect(screen.getByTestId("new-agent-submit")).toBeDisabled();
  });

  it("reuses the created agent on retry when session start fails instead of duplicating it", async () => {
    mockCreateOmniAgent.mockResolvedValue({ id: "ag-99", name: "Release Owner" });
    mockSessionStart.create
      .mockRejectedValueOnce(new Error("Host temporarily disconnected"))
      .mockResolvedValueOnce({ session: { id: "sess-99" }, prompt: "Own releases" });
    mockClaimOmniAgentThread.mockResolvedValue({
      agent_id: "ag-99",
      conversation_id: "sess-99",
      claimed: true,
    });

    renderView();
    fireEvent.change(screen.getByTestId("new-agent-prompt-input"), {
      target: { value: "Own releases" },
    });
    fireEvent.click(screen.getByTestId("new-agent-submit"));

    await screen.findByTestId("new-agent-error");
    expect(mockCreateOmniAgent).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByTestId("new-agent-submit"));
    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith("/c/sess-99");
    });
    expect(mockCreateOmniAgent).toHaveBeenCalledTimes(1);
    expect(mockSessionStart.create).toHaveBeenCalledTimes(2);
  });

  it("shows a calm error message when agent creation fails", async () => {
    mockCreateOmniAgent.mockRejectedValue(new Error("HTTP 500 internal stack"));

    renderView();
    fireEvent.change(screen.getByTestId("new-agent-prompt-input"), {
      target: { value: "Own release triage" },
    });
    fireEvent.click(screen.getByTestId("new-agent-submit"));

    const alert = await screen.findByTestId("new-agent-error");
    expect(alert.textContent).toContain("Could not start the new agent right now");
    expect(alert.textContent).not.toContain("500");
  });
});
