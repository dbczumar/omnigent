// The delete-confirmation card: the delete tool returned at once, and only Delete here deletes.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DeleteConfirmation } from "@/lib/deleteConfirmationsApi";
import {
  DeleteConfirmationCard,
  isDeleteConfirmationToolName,
  parseDeleteConfirmationCard,
} from "./DeleteConfirmationCard";

const api = vi.hoisted(() => ({
  getDeleteConfirmation: vi.fn(),
  decideDeleteConfirmation: vi.fn(),
  listDeleteConfirmations: vi.fn(),
}));

vi.mock("@/lib/deleteConfirmationsApi", async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  ...api,
}));

const PENDING: DeleteConfirmation = {
  id: "c1",
  target: "goal",
  target_id: "g1",
  name: "Ship the launch",
  agent_id: "a1",
  session_id: "s1",
  status: "pending",
  created_at: 1,
};

const RESULT = {
  status: "pending_user_confirmation",
  confirmation_id: "c1",
  blocking: false,
  card: { type: "omni_delete_confirmation", confirmation: "c1", target: "goal", name: "Ship" },
};

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <DeleteConfirmationCard fence={{ confirmationId: "c1", target: "goal", name: "Ship" }} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  api.getDeleteConfirmation.mockResolvedValue(PENDING);
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("parseDeleteConfirmationCard", () => {
  it("reads the typed card from a JSON result or an MCP text block", () => {
    const fence = { confirmationId: "c1", target: "goal", name: "Ship" };
    expect(parseDeleteConfirmationCard(JSON.stringify(RESULT))).toEqual(fence);
    expect(parseDeleteConfirmationCard([{ type: "text", text: JSON.stringify(RESULT) }])).toEqual(
      fence,
    );
  });

  it("ignores other cards and errors", () => {
    expect(parseDeleteConfirmationCard({ card: { type: "omni_skill_save" } })).toBeNull();
    expect(parseDeleteConfirmationCard({ error: "nope", card: RESULT.card })).toBeNull();
    expect(parseDeleteConfirmationCard({ card: { ...RESULT.card, target: "task" } })).toBeNull();
  });

  it("matches the goal delete tool with or without its MCP prefix", () => {
    expect(isDeleteConfirmationToolName("sys_goal_delete")).toBe(true);
    expect(isDeleteConfirmationToolName("mcp__omnigent__factory__sys_goal_delete")).toBe(true);
    expect(isDeleteConfirmationToolName("sys_goal_update")).toBe(false);
  });
});

describe("DeleteConfirmationCard", () => {
  it("asks with Delete and Keep it", async () => {
    renderCard();
    const remove = await screen.findByRole("button", { name: "Delete" });
    expect(remove.className).toContain("min-h-[44px]");
    expect(screen.getByText("Delete this goal?")).toBeTruthy();
    expect(screen.getByText("Ship the launch")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Keep it" })).toBeTruthy();
  });

  it("deletes only on Delete and then shows the outcome", async () => {
    api.decideDeleteConfirmation.mockResolvedValue({ ...PENDING, status: "deleted" });
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await waitFor(() => expect(screen.getByText("Deleted: goal")).toBeTruthy());
    expect(api.decideDeleteConfirmation).toHaveBeenCalledWith("c1", "approve");
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
  });

  it("keeps it on Keep it", async () => {
    api.decideDeleteConfirmation.mockResolvedValue({ ...PENDING, status: "kept" });
    renderCard();
    fireEvent.click(await screen.findByRole("button", { name: "Keep it" }));
    await waitFor(() => expect(screen.getByText("Kept: goal")).toBeTruthy());
    expect(api.decideDeleteConfirmation).toHaveBeenCalledWith("c1", "deny");
  });

  it("shows an answer given elsewhere instead of live buttons", async () => {
    api.getDeleteConfirmation.mockResolvedValue({ ...PENDING, status: "withdrawn" });
    renderCard();
    expect(await screen.findByText("No longer waiting: goal")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
  });
});
