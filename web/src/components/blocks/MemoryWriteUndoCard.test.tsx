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
});
