import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { CHUNK_RETRY_MS } from "@/components/BrowserPane/designTools/retryingChunk";
import { ChunkLoadErrorBoundary } from "@/components/ChunkLoadErrorBoundary";

// Each test loads the surface afresh: the chunk's state is kept per module.
async function loadSurface() {
  vi.resetModules();
  return (await import("./TerminalPaneSurface")).TerminalPaneSurface;
}

// The terminal's chunk can't load while the server is down.
const chunk = vi.hoisted(() => ({ broken: true }));
vi.mock("@/components/blocks/TerminalView", () => ({
  get TerminalView() {
    if (chunk.broken) {
      throw new TypeError("Failed to fetch dynamically imported module: /assets/TerminalView.js");
    }
    return () => <textarea aria-label="terminal input" />;
  },
}));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  sessionStorage.clear();
});

it("keeps the page when the terminal's chunk fails, and shows the terminal once it loads", async () => {
  vi.useFakeTimers();
  vi.spyOn(console, "warn").mockImplementation(() => {});
  const reload = vi.fn();
  vi.stubGlobal("location", { reload });
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
  chunk.broken = true;
  const TerminalPaneSurface = await loadSurface();
  render(
    <ChunkLoadErrorBoundary>
      <p>Composer</p>
      <TerminalPaneSurface
        conversationId="conv_outage"
        terminal={{ id: "terminal_main" }}
        readOnly={false}
        active={false}
        focusOnConnect={() => false}
      />
    </ChunkLoadErrorBoundary>,
  );
  await act(() => vi.advanceTimersByTimeAsync(20));
  // A reload while the server is down would land on the browser's error page.
  expect(reload).not.toHaveBeenCalled();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("Composer")).toBeTruthy();
  expect(screen.queryByLabelText("terminal input")).toBeNull();

  chunk.broken = false;
  await act(() => vi.advanceTimersByTimeAsync(CHUNK_RETRY_MS));
  expect(screen.getByLabelText("terminal input")).toBeTruthy();
  expect(reload).not.toHaveBeenCalled();
});

it("reloads the page when the server answers but the terminal's chunk is gone after a deploy", async () => {
  vi.useFakeTimers();
  vi.spyOn(console, "warn").mockImplementation(() => {});
  const reload = vi.fn();
  vi.stubGlobal("location", { reload });
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
  const fetchPage = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
  vi.stubGlobal("fetch", fetchPage);
  chunk.broken = true;
  const TerminalPaneSurface = await loadSurface();
  render(
    <TerminalPaneSurface
      conversationId="conv_deploy"
      terminal={{ id: "terminal_main" }}
      readOnly={false}
      active={false}
      focusOnConnect={() => false}
    />,
  );
  await act(() => vi.advanceTimersByTimeAsync(CHUNK_RETRY_MS + 20));
  expect(reload).not.toHaveBeenCalled();

  // The server is back on a new build: its page answers, and the old chunk never will.
  fetchPage.mockResolvedValue(Response.json({ server_started_at: 1_767_000_000 }));
  await act(() => vi.advanceTimersByTimeAsync(2 * CHUNK_RETRY_MS + 20));
  expect(reload).toHaveBeenCalledTimes(1);
});
