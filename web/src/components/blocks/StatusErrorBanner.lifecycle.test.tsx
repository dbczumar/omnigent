import type * as IdentityModule from "@/lib/identity";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bubbleKey } from "@/components/chat/chatBubbleParts";
import { buildBubbles } from "@/lib/renderItems";
import {
  handleSessionEvent,
  pumpStreamEvents,
  useChatStore,
  type PendingUserMessage,
} from "@/store/chatStore";
import {
  conv,
  defaultFetchHandler,
  fetchMock,
  mockResponse,
  pushableStream,
  readConversationRows,
  seedConversationsCache,
  sse,
} from "@/store/chatStore.testHarness";
import { conversationRegistry } from "@/store/conversationRegistry";
import { BlockRenderer } from "./BlockRenderer";

// The shared store harness resets this stubbed identity after each test.
vi.mock("@/lib/identity", async (importOriginal) => {
  const actual = await importOriginal<typeof IdentityModule>();
  return {
    ...actual,
    getCurrentAuthorId: vi.fn<() => string | null>(() => null),
    getCurrentUserId: vi.fn<() => string | null>(() => null),
    subscribeIdentity: vi.fn(actual.subscribeIdentity),
  };
});

const conversationId = "conv_harness_banner";
const HARNESS_BANNER = "The harness isn't set up on the host, so this session can't start.";
const HARNESS_REFUSAL = {
  code: "harness_not_configured",
  message: "Cannot validate caller settings with the selected Claude CLI.",
};
const HELLO = [{ type: "input_text" as const, text: "hello" }];
/** A first message the server holds until the terminal launch it is waiting on. */
const WAITING_FOR_LAUNCH: PendingUserMessage = {
  tempId: "tmp_1",
  content: HELLO,
  posted: true,
  pendingId: "pend_1",
};

/** The chat transcript's cards, rendered from the live store. */
function Transcript() {
  const blocks = useChatStore((s) => s.blocks);
  const activeResponse = useChatStore((s) => s.activeResponse);
  return (
    <>
      {buildBubbles(blocks, activeResponse).map((bubble) =>
        "items" in bubble ? (
          <BlockRenderer key={bubbleKey(bubble)} items={bubble.items} sessionStatus="idle" />
        ) : null,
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
    seedConversationsCache([conv(conversationId, "running")]);
    useChatStore.setState({ pendingUserMessages: [WAITING_FOR_LAUNCH] });
    render(<Transcript />);

    status("failed", { error: HARNESS_REFUSAL });
    expect(screen.queryByText(HARNESS_BANNER)).toBeNull();
    expect(screen.queryByTestId("error-headline")).toBeNull();
    const state = useChatStore.getState();
    expect(state.sessionStatus).toBe("launching");
    expect(state.status).toBe("streaming");
    expect(state.pendingUserMessages).toEqual([WAITING_FOR_LAUNCH]);
    expect(readConversationRows().find((row) => row.id === conversationId)?.status).toBe("running");

    runTurn("resp_first");
    expect(screen.queryByTestId("error-headline")).toBeNull();
  });

  it.each<[string, PendingUserMessage]>([
    ["a turn outlived", { ...WAITING_FOR_LAUNCH, outlivedTurn: true }],
    ["sent into a running pane", { ...WAITING_FOR_LAUNCH, sentMidTurn: true }],
    ["the server never held", { tempId: "tmp_1", content: HELLO, posted: true }],
  ])("shows the refusal beside a message %s", (_label, pending) => {
    useChatStore.setState({ pendingUserMessages: [pending] });
    render(<Transcript />);

    status("failed", { error: HARNESS_REFUSAL });
    expect(screen.getByText(HARNESS_BANNER)).toBeInTheDocument();
    expect(useChatStore.getState().sessionStatus).toBe("failed");
  });

  it("shows a real refusal and clears it once a turn succeeds", () => {
    render(<Transcript />);

    status("failed", { error: HARNESS_REFUSAL });
    expect(screen.getByText(HARNESS_BANNER)).toBeInTheDocument();

    runTurn("resp_next");
    expect(screen.queryByText(HARNESS_BANNER)).toBeNull();
    expect(useChatStore.getState().blocks.filter((b) => b.type === "error")).toEqual([]);
  });

  it("clears the refusal when the stream completes a turn", async () => {
    render(<Transcript />);
    status("failed", { error: HARNESS_REFUSAL });
    expect(screen.getByText(HARNESS_BANNER)).toBeInTheDocument();

    const sink = pushableStream();
    const pump = pumpStreamEvents(
      conversationId,
      sink.stream,
      new AbortController(),
      useChatStore.setState as unknown as Parameters<typeof pumpStreamEvents>[3],
      useChatStore.getState as unknown as Parameters<typeof pumpStreamEvents>[4],
    );
    await act(async () => {
      sink.push(sse("response.created", { id: "resp_next", status: "in_progress", output: [] }));
      sink.push(sse("response.completed", { id: "resp_next", status: "completed", output: [] }));
      sink.push("data: [DONE]\n\n");
      sink.close();
      await pump;
    });
    expect(screen.queryByText(HARNESS_BANNER)).toBeNull();
  });

  it("keeps the refusal while the session only reports running", () => {
    render(<Transcript />);

    status("failed", { error: HARNESS_REFUSAL });
    status("running", { responseId: "resp_next" });
    expect(screen.getByText(HARNESS_BANNER)).toBeInTheDocument();
  });

  it.each([
    [[{ pending_id: "pend_1", content: HELLO }], false],
    [[], true],
  ])("on reload with pending inputs %j, shows the banner: %s", async (pendingInputs, shown) => {
    useChatStore.setState({ conversationId: null, status: "idle" });
    fetchMock.mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.split("?")[0] === `/v1/sessions/${conversationId}` && !init?.method) {
        return mockResponse({
          id: conversationId,
          agent_id: "agent_xyz",
          status: "failed",
          created_at: 0,
          items: [],
          pending_inputs: pendingInputs,
          last_task_error: HARNESS_REFUSAL,
        });
      }
      return defaultFetchHandler(input, init);
    });
    render(<Transcript />);

    await act(() => useChatStore.getState().switchTo(conversationId));
    expect(screen.queryByText(HARNESS_BANNER) !== null).toBe(shown);
  });
});
