import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { CHUNK_RETRY_MS } from "@/components/BrowserPane/designTools/retryingChunk";
import { ChunkLoadErrorBoundary } from "@/components/ChunkLoadErrorBoundary";

import { TerminalPaneSurface } from "./TerminalPaneSurface";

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
