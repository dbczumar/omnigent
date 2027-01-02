import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProactiveWatchesSection } from "@/components/omniAgents/ProactiveWatchesSection";
import * as proactiveApi from "@/lib/proactiveApi";

vi.mock("@/lib/proactiveApi", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/proactiveApi")>();
  return {
    ...actual,
    listAgentWatches: vi.fn(),
    listAgentNotices: vi.fn(),
    updateAgentWatch: vi.fn(),
    resolveAgentWatch: vi.fn(),
    resolveAgentNotice: vi.fn(),
  };
});

function renderSection(agentId = "agent-1") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ProactiveWatchesSection agentId={agentId} />
    </QueryClientProvider>,
  );
}

describe("ProactiveWatchesSection", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders active watch with scope & cadence, supports editing and stopping, and shows blocker notices", async () => {
    vi.mocked(proactiveApi.listAgentWatches).mockResolvedValue([
      {
        id: "w-1",
        agent_id: "agent-1",
        target_ref: "deploys/prod-east",
        source: "deploys",
        title: "Watch prod rollout",
        check_interval_seconds: 120,
        ttl_seconds: 14400,
        state: "active",
        started_at: 1_700_000_000,
        check_count: 1,
      },
    ]);
    vi.mocked(proactiveApi.listAgentNotices).mockResolvedValue([
      {
        id: "n-1",
        agent_id: "agent-1",
        kind: "auth_required",
        title: "Scheduling blocked: connector sign-in required",
        detail: "Reconnect the deploys connector to keep polling.",
        occurrences: 1,
        created_at: 1_700_000_010,
        updated_at: 1_700_000_010,
      },
    ]);
    vi.mocked(proactiveApi.updateAgentWatch).mockResolvedValue({
      id: "w-1",
      agent_id: "agent-1",
      target_ref: "deploys/prod-global",
      source: "deploys",
      title: "Watch prod rollout",
      check_interval_seconds: 60,
      ttl_seconds: 14400,
      state: "active",
      started_at: 1_700_000_000,
      check_count: 1,
    });
    vi.mocked(proactiveApi.resolveAgentWatch).mockResolvedValue({
      id: "w-1",
      agent_id: "agent-1",
      target_ref: "deploys/prod-global",
      source: "deploys",
      title: "Watch prod rollout",
      check_interval_seconds: 60,
      ttl_seconds: 14400,
      state: "canceled",
      started_at: 1_700_000_000,
      check_count: 1,
    });
    vi.mocked(proactiveApi.resolveAgentNotice).mockResolvedValue(undefined);

    renderSection();

    expect(await screen.findByText("Watch prod rollout")).toBeInTheDocument();
    expect(screen.getByText("deploys/prod-east")).toBeInTheDocument();
    expect(screen.getByTestId("watch-cadence-w-1")).toHaveTextContent("Every 2m");
    expect(
      screen.getByText("Scheduling blocked: connector sign-in required"),
    ).toBeInTheDocument();

    // Edit scope and cadence inline.
    fireEvent.click(screen.getByRole("button", { name: "Edit watch Watch prod rollout" }));
    fireEvent.change(screen.getByLabelText("Watch scope"), {
      target: { value: "deploys/prod-global" },
    });
    fireEvent.change(screen.getByLabelText("Watch cadence"), {
      target: { value: "60" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(proactiveApi.updateAgentWatch).toHaveBeenCalledWith("agent-1", "w-1", {
        target_ref: "deploys/prod-global",
        check_interval_seconds: 60,
      });
    });

    // Stop watch.
    fireEvent.click(screen.getByRole("button", { name: "Stop watch Watch prod rollout" }));
    await waitFor(() => {
      expect(proactiveApi.resolveAgentWatch).toHaveBeenCalledWith("agent-1", "w-1", undefined);
    });

    // Dismiss blocker notice.
    fireEvent.click(
      screen.getByRole("button", {
        name: "Dismiss Scheduling blocked: connector sign-in required",
      }),
    );
    await waitFor(() => {
      expect(proactiveApi.resolveAgentNotice).toHaveBeenCalledWith("agent-1", "n-1");
    });
  });
});
