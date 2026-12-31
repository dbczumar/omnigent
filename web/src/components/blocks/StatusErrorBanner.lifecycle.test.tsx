import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { buildBubbles } from "@/lib/renderItems";
import { handleSessionEvent, useChatStore } from "@/store/chatStore";
import { conversationRegistry } from "@/store/conversationRegistry";
import { BlockRenderer } from "./BlockRenderer";

const conversationId = "conv_harness_banner";
const HARNESS_BANNER = "The harness isn't set up on the host, so this session can't start.";
const HARNESS_REFUSAL = {
  code: "harness_not_configured",
  message: "Cannot validate caller settings with the selected Claude CLI.",
};

/** The chat transcript's cards, rendered from the live store. */
function Transcript() {
  const blocks = useChatStore((s) => s.blocks);
  const activeResponse = useChatStore((s) => s.activeResponse);
  return (
    <>
      {buildBubbles(blocks, activeResponse).map((bubble, index) =>
        "items" in bubble ? <BlockRenderer key={index} items={bubble.items} /> : null,
      )}
    </>
  );
}

function status(
  next: "running" | "idle" | "failed",
  extra: { responseId?: string; error?: typeof HARNESS_REFUSAL } = {},
) {
  act(() => {
    handleSessionEvent({ type: "session_status", conversationId, status: next, ...extra });
  });
}

function runTurn(responseId: string) {
  status("running", { responseId });
  status("idle", { responseId });
}

beforeEach(() => {
  useChatStore.setState({
    conversationId,
    isNativeTerminalSession: true,
    sessionStatus: "launching",
    status: "streaming",
    activeResponse: null,
    blocks: [],
    pendingUserMessages: [],
  });
});

afterEach(() => {
  cleanup();
  conversationRegistry.clear();
  useChatStore.setState({ conversationId: null, blocks: [], pendingUserMessages: [] });
});

describe("harness error banner", () => {
  it("stays off while the terminal starts for a message waiting on the launch", () => {
    useChatStore.setState({
      pendingUserMessages: [
        {
          tempId: "tmp_1",
          content: [{ type: "input_text", text: "hello" }],
          posted: true,
          pendingId: "pend_1",
        },
      ],
    });
    render(<Transcript />);

    status("failed", { error: HARNESS_REFUSAL });
    expect(screen.queryByText(HARNESS_BANNER)).toBeNull();
    expect(screen.queryByTestId("error-headline")).toBeNull();

    runTurn("resp_first");
    expect(screen.queryByTestId("error-headline")).toBeNull();
  });

  it("shows a real refusal and clears it once a turn succeeds", () => {
    render(<Transcript />);

    status("failed", { error: HARNESS_REFUSAL });
    expect(screen.getByText(HARNESS_BANNER)).toBeInTheDocument();

    runTurn("resp_next");
    expect(screen.queryByText(HARNESS_BANNER)).toBeNull();
    expect(useChatStore.getState().blocks.filter((b) => b.type === "error")).toEqual([]);
  });

  it("keeps the refusal while the session only reports running", () => {
    render(<Transcript />);

    status("failed", { error: HARNESS_REFUSAL });
    status("running", { responseId: "resp_next" });
    expect(screen.getByText(HARNESS_BANNER)).toBeInTheDocument();
  });
});
