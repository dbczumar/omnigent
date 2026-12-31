// A message sent while the agent works stays on screen through an Interrupt, since the
// server still saves it, until the saved item takes its place.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { StickToBottom } from "use-stick-to-bottom";
import { afterEach, describe, expect, it, vi } from "vitest";

import type * as IdentityModule from "@/lib/identity";
import { CapabilitiesProvider } from "@/lib/CapabilitiesContext";
import { FALLBACK_SERVER_INFO } from "@/lib/capabilities";
import { handleSessionEvent, useChatStore } from "@/store/chatStore";
import { conv, seedConversationsCache } from "@/store/chatStore.testHarness";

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
  it("keeps a message sent during the turn until its saved item arrives", async () => {
    useChatStore.setState({
      conversationId: "conv_abc",
      abortController: new AbortController(),
      status: "streaming",
      sessionStatus: "running",
      activeResponse: { responseId: "resp_1", state: "streaming", error: null },
    });
    seedConversationsCache([conv("conv_abc", "running")]);
    renderTranscript();

    await act(() => useChatStore.getState().send(MESSAGE, "agent_xyz"));
    expect(screen.getByText(MESSAGE)).toBeInTheDocument();

    act(() => useChatStore.getState().stop());
    await vi.waitFor(() => expect(useChatStore.getState().stopRequested).toBe(false));
    expect(useChatStore.getState().activeResponse?.state).toBe("cancelled");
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
