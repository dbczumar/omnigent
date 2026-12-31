// A message sent just before Interrupt reaches the server after the stop, so the server
// still saves it; its bubble stays on screen until the saved item takes its place.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { StickToBottom } from "use-stick-to-bottom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type * as IdentityModule from "@/lib/identity";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { handleSessionEvent, useChatStore } from "@/store/chatStore";
import {
  conv,
  defaultFetchHandler,
  fetchMock,
  mockResponse,
  seedConversationsCache,
} from "@/store/chatStore.testHarness";

import { Transcript } from "./Transcript";

// The store harness resets the viewer's identity between tests.
vi.mock("@/lib/identity", async (importOriginal) => {
  const actual = await importOriginal<typeof IdentityModule>();
  return {
    ...actual,
    getCurrentAuthorId: vi.fn<() => string | null>(() => null),
    getCurrentUserId: vi.fn<() => string | null>(() => null),
    subscribeIdentity: vi.fn(actual.subscribeIdentity),
  };
});

const MESSAGE = "One more thing: if it rains, what's our backup for the sailing trip?";

afterEach(() => cleanup());

function renderTranscript() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={["/c/conv_abc"]}>
        <CapabilitiesProvider info={FALLBACK_SERVER_INFO}>
          <StickToBottom>
            <Transcript
              setConversationEl={vi.fn()}
              containerEl={null}
              scroller={null}
              setScroller={vi.fn()}
              sendScrollNonce={0}
              hasMoreHistory={false}
              loadingMoreHistory={false}
              isMobileViewport={true}
              showsWorking={false}
              agentsError={null}
              sandboxLaunching={false}
              spacerMeasureRef={{ current: null }}
            />
          </StickToBottom>
        </CapabilitiesProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Transcript after an Interrupt", () => {
  it("keeps a message sent just before Interrupt until its saved item arrives", async () => {
    useChatStore.setState({
      conversationId: "conv_abc",
      abortController: new AbortController(),
      isNativeTerminalSession: true,
      status: "streaming",
      sessionStatus: "running",
      activeResponse: { responseId: "resp_1", state: "streaming", error: null },
    });
    seedConversationsCache([conv("conv_abc", "running")]);
    // The message's POST is still on its way when Interrupt is pressed.
    let accept: () => void = () => {};
    fetchMock.mockImplementation((input, init) => {
      const body = typeof init?.body === "string" ? init.body : "";
      if (String(input).endsWith("/v1/sessions/conv_abc/events") && body.includes('"message"')) {
        return new Promise<Response>((resolve) => {
          accept = () => resolve(mockResponse({ queued: true, pending_id: "pending_1" }));
        });
      }
      return defaultFetchHandler(input, init);
    });
    renderTranscript();

    let sent: Promise<void> = Promise.resolve();
    act(() => {
      sent = useChatStore.getState().send(MESSAGE, "agent_xyz");
    });
    await screen.findByText(MESSAGE);

    act(() => useChatStore.getState().stop());
    await vi.waitFor(() => expect(useChatStore.getState().stopRequested).toBe(false));
    expect(useChatStore.getState().activeResponse?.state).toBe("cancelled");
    expect(screen.getByText(MESSAGE)).toBeInTheDocument();

    await act(async () => {
      accept();
      await sent;
    });
    // The server then ends the turn on the stream.
    act(() => {
      handleSessionEvent({ type: "session_interrupted", requestedAt: Date.now() / 1000 });
      handleSessionEvent({ type: "session_status", conversationId: "conv_abc", status: "idle" });
    });
    expect(screen.getByText(MESSAGE)).toBeInTheDocument();

    act(() =>
      handleSessionEvent({
        type: "session_input_consumed",
        itemId: "msg_saved",
        itemType: "message",
        data: { role: "user", content: [{ type: "input_text", text: MESSAGE }] },
      }),
    );
    expect(useChatStore.getState().pendingUserMessages).toEqual([]);
    expect(screen.getAllByText(MESSAGE)).toHaveLength(1);
  });
});
