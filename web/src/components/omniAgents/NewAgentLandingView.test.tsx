import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { mockNavigate, mockCreateOmniAgent, mockGetOmniAgentThread } = vi.hoisted(() => ({
  mockNavigate: vi.fn(),
  mockCreateOmniAgent: vi.fn(),
  mockGetOmniAgentThread: vi.fn(),
}));

vi.mock("@/lib/routing", () => ({
  useNavigate: () => mockNavigate,
}));

vi.mock("@/lib/omniAgentsApi", () => ({
  OMNI_AGENTS_QUERY_KEY: ["omni-agents"],
  createOmniAgent: mockCreateOmniAgent,
  getOmniAgentThread: mockGetOmniAgentThread,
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
  });

  it("renders zero-form greeting, starters, and single message input", () => {
    renderView();
    expect(screen.getByTestId("new-agent-landing")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "New agent" })).toBeInTheDocument();
    expect(screen.getByTestId("new-agent-prompt-input")).toBeInTheDocument();
    // Zero multi-field setup inputs (no name/model/repo text inputs).
    expect(screen.queryAllByRole("combobox")).toHaveLength(0);
  });

  it("creates a persistent agent and navigates to its thread on submit", async () => {
    mockCreateOmniAgent.mockResolvedValue({ id: "ag-42", name: "PR Reviewer" });
    mockGetOmniAgentThread.mockResolvedValue({ conversation_id: "conv-42" });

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
      expect(mockNavigate).toHaveBeenCalledWith("/c/conv-42");
    });
  });

  it("falls back to agent landing route when thread is not ready yet", async () => {
    mockCreateOmniAgent.mockResolvedValue({ id: "ag-7", name: "On-Call" });
    mockGetOmniAgentThread.mockRejectedValue(new Error("warming"));

    renderView();
    fireEvent.click(screen.getByRole("button", { name: /Catch me up/i }));

    await waitFor(() => {
      expect(mockNavigate).toHaveBeenCalledWith("/?agent=ag-7&project=On-Call");
    });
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
