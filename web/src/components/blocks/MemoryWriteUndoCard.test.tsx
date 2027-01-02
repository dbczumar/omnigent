import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MemoryWriteUndoCard, parseMemoryWriteResult } from "./MemoryWriteUndoCard";

const authenticatedFetchMock = vi.fn();
vi.mock("@/lib/identity", () => ({
  authenticatedFetch: (...args: unknown[]) => authenticatedFetchMock(...args),
}));

describe("MemoryWriteUndoCard", () => {
  beforeEach(() => {
    authenticatedFetchMock.mockReset();
  });

  it("returns null for errored memory_write tool outputs", () => {
    expect(
      parseMemoryWriteResult(
        { path: "/user/style", content: "concise" },
        JSON.stringify({ error: "server returned 403" }),
      ),
    ).toBeNull();
  });

  it("shows private scope and deletes newly saved preference on Undo", async () => {
    authenticatedFetchMock.mockResolvedValue({
      ok: true,
      json: async () => ({ deleted: true }),
    });

    render(
      <MemoryWriteUndoCard
        arguments={{ path: "/user/updates", content: "2 bullets max" }}
        output={JSON.stringify({
          path: "/user/updates",
          content: "2 bullets max",
          description: "Keep updates to 2 bullets",
          existed: false,
          previous_content: null,
          previous_description: null,
        })}
      />,
    );

    expect(screen.getByText("Saved privately (only you)")).toBeTruthy();
    expect(screen.getByText("/user/updates")).toBeTruthy();
    expect(screen.getByText("Keep updates to 2 bullets")).toBeTruthy();

    const undoButton = screen.getByTestId("memory-write-undo-button");
    expect(undoButton.className).toContain("min-h-[44px]");
    fireEvent.click(undoButton);

    await waitFor(() => {
      expect(screen.getByRole("status").textContent).toContain("removed from your private memory");
    });
    expect(authenticatedFetchMock).toHaveBeenCalledWith(
      "/v1/memory/entry?path=%2Fuser%2Fupdates",
      expect.objectContaining({ method: "DELETE" }),
    );
  });

  it("restores previous snapshot on Undo when an existing preference was overwritten", async () => {
    authenticatedFetchMock.mockResolvedValue({
      ok: true,
      json: async () => ({ path: "/user/updates", content: "formal memo" }),
    });

    render(
      <MemoryWriteUndoCard
        arguments={{ path: "/user/updates", content: "casual 2 bullets" }}
        output={JSON.stringify({
          path: "/user/updates",
          content: "casual 2 bullets",
          description: "Casual updates",
          existed: true,
          previous_content: "formal memo",
          previous_description: "Formal memo style",
        })}
      />,
    );

    fireEvent.click(screen.getByTestId("memory-write-undo-button"));

    await waitFor(() => {
      expect(screen.getByRole("status").textContent).toContain("restored previous private note");
    });
    expect(authenticatedFetchMock).toHaveBeenCalledWith(
      "/v1/memory/entry",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({
          path: "/user/updates",
          content: "formal memo",
          description: "Formal memo style",
        }),
      }),
    );
  });
});
