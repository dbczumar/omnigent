import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RecoveryAsk } from "@/lib/globalTasksApi";
import { authenticatedFetch } from "@/lib/identity";
import { RecoveryAnswers } from "@/pages/globalTasks/RecoveryAnswers";

vi.mock("@/lib/identity", () => ({ authenticatedFetch: vi.fn() }));

const fetchMock = vi.mocked(authenticatedFetch);

const ask: RecoveryAsk = {
  id: "r-1",
  question: "Its worker crashed 3 times. Retry it?",
  options: [
    { id: "retry", label: "Retry" },
    { id: "cancel", label: "Cancel task" },
  ],
  ticket_ids: ["t-1"],
  raised_at: 1,
  cause: { kind: "worker_crashed" },
};

function mount(onRow = vi.fn(), shown: RecoveryAsk = ask) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      {/* The row opens the task; an answer mustn't. */}
      <div onClick={onRow}>
        <RecoveryAnswers taskId="t-1" ask={shown} />
      </div>
    </QueryClientProvider>,
  );
  const rerender = (next: RecoveryAsk) =>
    view.rerender(
      <QueryClientProvider client={client}>
        <div onClick={onRow}>
          <RecoveryAnswers taskId="t-1" ask={next} />
        </div>
      </QueryClientProvider>,
    );
  return { onRow, rerender };
}

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
});

describe("RecoveryAnswers", () => {
  it("posts the picked answer once, first answer in the primary color, without opening the task", async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ status: "running" }), { status: 202 }),
    );
    const { onRow } = mount();
    expect(screen.getByRole("button", { name: "Retry" })).toHaveClass("bg-pink-600");
    expect(screen.getByRole("button", { name: "Cancel task" })).not.toHaveClass("bg-pink-600");
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(screen.getByTestId("answer-sending-t-1")).toHaveTextContent("Retry…"),
    );
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [path, init] = fetchMock.mock.calls[0];
    expect(path).toBe("/v1/omni-agents/recovery-asks/r-1/answer");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ option: "retry" });
    expect(screen.queryByRole("button", { name: "Cancel task" })).toBeNull();
    expect(onRow).not.toHaveBeenCalled();
  });

  it("treats an ask someone already answered as answered", async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ status: "running" }), { status: 409 }),
    );
    mount();
    fireEvent.click(screen.getByRole("button", { name: "Cancel task" }));
    await waitFor(() => expect(screen.getByTestId("answer-sending-t-1")).toBeInTheDocument());
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("offers the answers again when the answer isn't sent", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: "down" }), { status: 500 }));
    mount();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not sent.");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("offers answers again when a failed action brings the ask back with a new question", async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ status: "running" }), { status: 202 }),
    );
    const { rerender } = mount();
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("answer-sending-t-1")).toBeInTheDocument());
    rerender({ ...ask, question: "The retry crashed too. Cancel it?" });
    expect(await screen.findByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});
