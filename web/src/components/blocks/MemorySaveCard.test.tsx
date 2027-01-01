// The memory-save card: the fact comes from its id, and the two choices are the person's.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { type MemorySaveApi, MemorySaveCard } from "./MemorySaveCard";

afterEach(cleanup);

const FENCE = { agentId: "agent_1", saveId: "mem_1" };

function renderCard(api: MemorySaveApi) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemorySaveCard fence={FENCE} api={api} />
    </QueryClientProvider>,
  );
}

describe("MemorySaveCard", () => {
  it("offers Save for everyone and Keep it mine, each a 44px phone target", async () => {
    renderCard({
      load: vi.fn(async () => ({ path: "/prefs/tone", text: "Keep replies short." })),
      answer: vi.fn(),
    });
    expect(await screen.findByText("Keep replies short.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Save for everyone" }).className).toContain(
      "min-h-[44px]",
    );
    expect(screen.getByRole("button", { name: "Keep it mine" }).className).toContain(
      "min-h-[44px]",
    );
  });

  it("answers Keep it mine and confirms it", async () => {
    const api: MemorySaveApi = {
      load: vi.fn(async () => ({ path: "/prefs/tone", text: "Keep replies short." })),
      answer: vi.fn(async () => ({ choice: "mine" as const })),
    };
    renderCard(api);
    fireEvent.click(await screen.findByRole("button", { name: "Keep it mine" }));
    await waitFor(() =>
      expect(screen.getByRole("status").textContent).toBe("Kept in your own memory"),
    );
    expect(api.answer).toHaveBeenCalledWith("agent_1", "mem_1", "mine");
  });

  it("says it is no longer waiting when the fact can't be loaded", async () => {
    renderCard({
      load: vi.fn(async () => {
        throw new Error("gone");
      }),
      answer: vi.fn(),
    });
    expect(await screen.findByText("No longer waiting.")).toBeTruthy();
  });
});
