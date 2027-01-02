// Needs you lists the deletions an agent asked about, each with one-click Delete or Keep it.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DeleteConfirmation } from "@/lib/deleteConfirmationsApi";
import { PendingDeletionsSection } from "./PendingDeletionsSection";

const api = vi.hoisted(() => ({
  listDeleteConfirmations: vi.fn(),
  decideDeleteConfirmation: vi.fn(),
}));

vi.mock("@/lib/deleteConfirmationsApi", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  ...api,
}));

function confirmation(overrides: Partial<DeleteConfirmation>): DeleteConfirmation {
  return {
    id: "c1",
    target: "goal",
    target_id: "g1",
    name: "Ship the launch",
    agent_id: "a1",
    session_id: null,
    status: "pending",
    created_at: 1,
    ...overrides,
  };
}

function renderSection(agentId?: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <PendingDeletionsSection agentId={agentId} />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("PendingDeletionsSection", () => {
  it("lists each pending goal and skill deletion", async () => {
    api.listDeleteConfirmations.mockResolvedValue([
      confirmation({}),
      confirmation({ id: "c2", target: "skill", target_id: "s1", name: "review-migrations" }),
    ]);
    renderSection();
    expect(await screen.findByText("Delete this goal?")).toBeTruthy();
    expect(screen.getByText("Delete this skill for everyone?")).toBeTruthy();
    expect(screen.getAllByTestId("pending-deletion")).toHaveLength(2);
  });

  it("shows only the given agent's deletions", async () => {
    api.listDeleteConfirmations.mockResolvedValue([
      confirmation({}),
      confirmation({ id: "c2", agent_id: "a2", name: "Other agent's goal" }),
    ]);
    renderSection("a1");
    expect(await screen.findByText("Ship the launch")).toBeTruthy();
    expect(screen.queryByText("Other agent's goal")).toBeNull();
  });

  it("answers in one click and drops the row", async () => {
    api.listDeleteConfirmations.mockResolvedValueOnce([confirmation({})]).mockResolvedValue([]);
    api.decideDeleteConfirmation.mockResolvedValue(confirmation({ status: "deleted" }));
    renderSection();
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.queryByTestId("pending-deletion")).toBeNull());
    expect(api.decideDeleteConfirmation).toHaveBeenCalledWith("c1", "approve");
  });

  it("renders nothing when no deletion waits", async () => {
    api.listDeleteConfirmations.mockResolvedValue([]);
    const { container } = renderSection();
    await waitFor(() => expect(api.listDeleteConfirmations).toHaveBeenCalled());
    expect(container.textContent).toBe("");
  });
});
