import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  dedupeMemoryWriteCards,
  MemoryWriteUndoCard,
  parseMemoryWriteResult,
} from "./MemoryWriteUndoCard";

const authenticatedFetchMock = vi.fn();
vi.mock("@/lib/identity", () => ({
  authenticatedFetch: (...args: unknown[]) => authenticatedFetchMock(...args),
}));

describe("MemoryWriteUndoCard", () => {
  beforeEach(() => {
    authenticatedFetchMock.mockReset();
    window.localStorage.clear();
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
    authenticatedFetchMock.mockImplementation((_url: string, init?: { method?: string }) => {
      if (init?.method === "DELETE") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ deleted: true }),
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          path: "/user/updates",
          content: "2 bullets max",
          description: "Keep updates to 2 bullets",
        }),
      });
    });

    render(
      <MemoryWriteUndoCard
        callId="call-new-1"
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
    expect(screen.getByText("Private preference")).toBeTruthy();
    expect(screen.queryByText("/user/updates")).toBeNull();
    expect(screen.getByText("Keep updates to 2 bullets")).toBeTruthy();

    const undoButton = screen.getByTestId("memory-write-undo-button");
    expect(undoButton.className).toContain("min-h-[44px]");
    fireEvent.click(undoButton);

    await waitFor(() => {
      expect(screen.getByRole("status").textContent).toContain("removed from your private memory");
    });
    expect(screen.queryByText("Saved privately (only you)")).toBeNull();
    expect(screen.getByText("Undone (private memory)")).toBeTruthy();
    expect(authenticatedFetchMock).toHaveBeenCalledWith(
      "/v1/memory/entry?path=%2Fuser%2Fupdates",
      expect.objectContaining({ method: "DELETE" }),
    );
  });

  it("restores previous snapshot on Undo when an existing preference was overwritten", async () => {
    authenticatedFetchMock.mockImplementation((_url: string, init?: { method?: string }) => {
      if (init?.method === "PUT") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ path: "/user/updates", content: "formal memo" }),
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          path: "/user/updates",
          content: "casual 2 bullets",
          description: "Casual updates",
        }),
      });
    });

    render(
      <MemoryWriteUndoCard
        callId="call-overwrite-1"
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

  it("preserves confirmed undone state across unmount and remount navigation", async () => {
    let deleted = false;
    authenticatedFetchMock.mockImplementation((_url: string, init?: { method?: string }) => {
      if (init?.method === "DELETE") {
        deleted = true;
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ deleted: true }),
        });
      }
      if (deleted) {
        return Promise.resolve({ ok: false, status: 404, json: async () => ({}) });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          path: "/user/nav-pref",
          content: "bullet style",
          description: "Bullet style",
        }),
      });
    });

    const props = {
      callId: "call-nav-1",
      arguments: { path: "/user/nav-pref", content: "bullet style" },
      output: JSON.stringify({
        path: "/user/nav-pref",
        content: "bullet style",
        description: "Bullet style",
        existed: false,
        previous_content: null,
        previous_description: null,
      }),
    };

    const { unmount } = render(<MemoryWriteUndoCard {...props} />);
    fireEvent.click(screen.getByTestId("memory-write-undo-button"));
    await waitFor(() => {
      expect(screen.getByRole("status").textContent).toContain("removed from your private memory");
    });

    // Simulate switching agents and returning to the same exchange.
    unmount();
    render(<MemoryWriteUndoCard {...props} />);

    expect(screen.queryByText("Saved privately (only you)")).toBeNull();
    expect(screen.queryByTestId("memory-write-undo-button")).toBeNull();
    expect(screen.getByText("Undone (private memory)")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toContain("removed from your private memory");
  });

  it("reconciles undone state from server 404 even when localStorage is empty", async () => {
    authenticatedFetchMock.mockResolvedValue({
      ok: false,
      status: 404,
      json: async () => ({ detail: "not found" }),
    });

    render(
      <MemoryWriteUndoCard
        callId="call-reload-1"
        arguments={{ path: "/user/reloaded", content: "terse" }}
        output={JSON.stringify({
          path: "/user/reloaded",
          content: "terse",
          description: "Terse replies",
          existed: false,
          previous_content: null,
          previous_description: null,
        })}
      />,
    );

    await waitFor(() => {
      expect(screen.getByRole("status").textContent).toContain("removed from your private memory");
    });
    expect(screen.queryByText("Saved privately (only you)")).toBeNull();
    expect(screen.queryByTestId("memory-write-undo-button")).toBeNull();
  });

  it("reconciles overwritten entry from server when prior snapshot was restored", async () => {
    authenticatedFetchMock.mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        path: "/user/overwrite-reload",
        content: "original note",
        description: "Original",
      }),
    });

    render(
      <MemoryWriteUndoCard
        callId="call-overwrite-reload-1"
        arguments={{ path: "/user/overwrite-reload", content: "new note" }}
        output={JSON.stringify({
          path: "/user/overwrite-reload",
          content: "new note",
          description: "New",
          existed: true,
          previous_content: "original note",
          previous_description: "Original",
        })}
      />,
    );

    await waitFor(() => {
      expect(screen.getByRole("status").textContent).toContain("restored previous private note");
    });
    expect(screen.queryByTestId("memory-write-undo-button")).toBeNull();
  });

  it("replaces internal agent preference paths with plain-language scope in both saved and undone states", async () => {
    const internalPath = "/agents/88c1e75e9f4a4c11b0d2/preferences";
    authenticatedFetchMock.mockImplementation((_url: string, init?: { method?: string }) => {
      if (init?.method === "DELETE") {
        return Promise.resolve({
          ok: true,
          status: 200,
          json: async () => ({ deleted: true }),
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          path: internalPath,
          content: "Use concise status bullets.",
          description: "Concise status bullets",
        }),
      });
    });

    const { container } = render(
      <MemoryWriteUndoCard
        callId="call-agent-pref-1"
        arguments={{ path: internalPath, content: "Use concise status bullets." }}
        output={JSON.stringify({
          path: internalPath,
          content: "Use concise status bullets.",
          description: "Concise status bullets",
          existed: false,
          previous_content: null,
          previous_description: null,
        })}
      />,
    );

    expect(screen.getByText("Saved privately (only you)")).toBeTruthy();
    expect(screen.getByText("Private preference")).toBeTruthy();
    expect(container.innerHTML).not.toContain("/agents/");
    expect(container.innerHTML).not.toContain("88c1e75e9f4a4c11b0d2");

    fireEvent.click(screen.getByTestId("memory-write-undo-button"));
    await waitFor(() => {
      expect(screen.getByText("Undone (private memory)")).toBeTruthy();
    });
    expect(container.innerHTML).not.toContain("/agents/");
    expect(container.innerHTML).not.toContain("88c1e75e9f4a4c11b0d2");
  });

  it("deduplicates identical memory_write cards in a turn while preserving the first undo snapshot", () => {
    const items = [
      { id: "text-1", details: null },
      {
        id: "call-1",
        details: {
          path: "/agents/agent-1/preferences",
          content: "Always lead with the verdict.",
          description: "Lead with the verdict",
          existed: false,
          previousContent: null,
          previousDescription: null,
        },
      },
      {
        id: "call-2",
        details: {
          path: "/agents/agent-1/preferences",
          content: "Always lead with the verdict.",
          description: "Lead with the verdict",
          existed: true,
          previousContent: "Always lead with the verdict.",
          previousDescription: "Lead with the verdict",
        },
      },
      {
        id: "call-3",
        details: {
          path: "/agents/agent-1/preferences",
          content: "Use 2 bullets max.",
          description: "Use 2 bullets max",
          existed: true,
          previousContent: "Always lead with the verdict.",
          previousDescription: "Lead with the verdict",
        },
      },
    ];

    const deduped = dedupeMemoryWriteCards(items, (item) => item.details);
    expect(deduped.map((item) => item.id)).toEqual(["text-1", "call-1", "call-3"]);
  });

  it("dedupes cards when paths differ only by leading/trailing slashes or description is omitted", () => {
    const items = [
      {
        id: "call-1",
        details: {
          path: "/agents/agent-1/preferences",
          content: "Always lead with the verdict.",
          description: "Lead with the verdict",
          existed: false,
          previousContent: null,
          previousDescription: null,
        },
      },
      {
        id: "call-2",
        details: {
          path: "agents/agent-1/preferences/",
          content: "Always lead with the verdict.",
          description: null,
          existed: true,
          previousContent: "Always lead with the verdict.",
          previousDescription: "Lead with the verdict",
        },
      },
    ];

    const deduped = dedupeMemoryWriteCards(items, (item) => item.details);
    expect(deduped.map((item) => item.id)).toEqual(["call-1"]);
  });

  it("immediately disables sibling Undo buttons while Undo is in flight and reconciles on completion", async () => {
    const prefPath = "/agents/agent-1/preferences";
    let resolveDelete: ((value: unknown) => void) | null = null;
    authenticatedFetchMock.mockImplementation((_url: string, init?: { method?: string }) => {
      if (init?.method === "DELETE") {
        return new Promise((resolve) => {
          resolveDelete = resolve;
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          path: prefPath,
          content: "Keep updates concise.",
          description: "Concise updates",
        }),
      });
    });

    const output1 = JSON.stringify({
      path: prefPath,
      content: "Keep updates concise.",
      description: "Concise updates",
      existed: false,
      previous_content: null,
      previous_description: null,
    });
    const output2 = JSON.stringify({
      path: "agents/agent-1/preferences",
      content: "Keep updates concise.",
      description: "Concise updates",
      existed: false,
      previous_content: null,
      previous_description: null,
    });

    render(
      <div>
        <MemoryWriteUndoCard
          callId="call-dup-1"
          arguments={{ path: prefPath, content: "Keep updates concise." }}
          output={output1}
        />
        <MemoryWriteUndoCard
          callId="call-dup-2"
          arguments={{ path: "agents/agent-1/preferences", content: "Keep updates concise." }}
          output={output2}
        />
      </div>,
    );

    const undoButtons = screen.getAllByTestId("memory-write-undo-button");
    expect(undoButtons).toHaveLength(2);

    fireEvent.click(undoButtons[0]!);
    // Sibling card must immediately enter pending state so a second Undo cannot be clicked.
    await waitFor(() => {
      const pendingButtons = screen.getAllByTestId("memory-write-undo-button");
      expect(pendingButtons).toHaveLength(2);
      expect(pendingButtons.every((btn) => (btn as HTMLButtonElement).disabled)).toBe(true);
    });

    resolveDelete!({
      ok: true,
      status: 200,
      json: async () => ({ deleted: true }),
    });

    await waitFor(() => {
      expect(screen.getAllByText("Undone (private memory)")).toHaveLength(2);
    });
    expect(screen.queryAllByTestId("memory-write-undo-button")).toHaveLength(0);
  });

  it("preserves in-flight Undo pending state and transitions to undone across streaming remounts", async () => {
    const prefPath = "/agents/agent-1/preferences";
    let resolveDelete: ((value: unknown) => void) | null = null;
    authenticatedFetchMock.mockImplementation((_url: string, init?: { method?: string }) => {
      if (init?.method === "DELETE") {
        return new Promise((resolve) => {
          resolveDelete = resolve;
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          path: prefPath,
          content: "Lead with the verdict.",
          description: "Verdict first",
        }),
      });
    });

    const props = {
      callId: "call-stream-undo-1",
      arguments: { path: prefPath, content: "Lead with the verdict." },
      output: JSON.stringify({
        path: prefPath,
        content: "Lead with the verdict.",
        description: "Verdict first",
        existed: false,
        previous_content: null,
        previous_description: null,
      }),
    };

    const { unmount } = render(<MemoryWriteUndoCard {...props} />);
    fireEvent.click(screen.getByTestId("memory-write-undo-button"));
    expect((screen.getByTestId("memory-write-undo-button") as HTMLButtonElement).disabled).toBe(
      true,
    );

    // Simulate a streaming partition transition remounting the card mid-flight.
    unmount();
    render(<MemoryWriteUndoCard {...props} />);

    const remountedButton = screen.getByTestId("memory-write-undo-button") as HTMLButtonElement;
    expect(remountedButton.disabled).toBe(true);
    expect(remountedButton.textContent).toContain("Undoing");

    resolveDelete!({
      ok: true,
      status: 200,
      json: async () => ({ deleted: true }),
    });

    await waitFor(() => {
      expect(screen.getByText("Undone (private memory)")).toBeTruthy();
    });
    expect(screen.queryByTestId("memory-write-undo-button")).toBeNull();
  });

  it("treats a 404 on DELETE as already undone instead of showing an error", async () => {
    const prefPath = "/agents/agent-1/preferences";
    authenticatedFetchMock.mockImplementation((_url: string, init?: { method?: string }) => {
      if (init?.method === "DELETE") {
        return Promise.resolve({
          ok: false,
          status: 404,
          json: async () => ({ detail: "not found" }),
        });
      }
      return Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          path: prefPath,
          content: "Use short bullets.",
          description: "Short bullets",
        }),
      });
    });

    render(
      <MemoryWriteUndoCard
        callId="call-404-undo-1"
        arguments={{ path: prefPath, content: "Use short bullets." }}
        output={JSON.stringify({
          path: prefPath,
          content: "Use short bullets.",
          description: "Short bullets",
          existed: false,
          previous_content: null,
          previous_description: null,
        })}
      />,
    );

    fireEvent.click(screen.getByTestId("memory-write-undo-button"));
    await waitFor(() => {
      expect(screen.getByText("Undone (private memory)")).toBeTruthy();
    });
    expect(screen.queryByTestId("memory-write-undo-button")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
