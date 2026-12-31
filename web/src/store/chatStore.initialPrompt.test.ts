import type * as IdentityModule from "@/lib/identity";
import { describe, expect, it, vi } from "vitest";
import {
  consumePendingInitialPrompt,
  onPendingInitialPrompt,
  sendInitialPromptsNoPageTook,
  setPendingInitialPrompt,
  useChatStore,
} from "./chatStore";
import type { PendingInitialPrompt, PendingUserMessage } from "./chatStore";
import { fetchMock, seedPendingInputs, seedSession, userMessage } from "./chatStore.testHarness";
import { conversationRegistry } from "./conversationRegistry";
import { launchNoteFor, resetLaunchNotesForTest, setLaunchNote } from "./launchNotes";

vi.mock("@/lib/identity", async (importOriginal) => {
  const actual = await importOriginal<typeof IdentityModule>();
  return {
    ...actual,
    getCurrentAuthorId: vi.fn<() => string | null>(() => null),
    getCurrentUserId: vi.fn<() => string | null>(() => null),
    subscribeIdentity: vi.fn(actual.subscribeIdentity),
  };
});

function postedMessages(sessionId: string): string[] {
  return fetchMock.mock.calls
    .filter(
      ([url, init]) =>
        String(url) === `/v1/sessions/${sessionId}/events` &&
        (init as RequestInit | undefined)?.method === "POST",
    )
    .map(([, init]) => String((init as RequestInit).body));
}

describe("sendInitialPromptsNoPageTook", () => {
  it("sends the first messages of a session no page is showing, in order, to its agent", async () => {
    seedSession("conv_left");
    setPendingInitialPrompt("conv_left", { text: "Triage the open bugs", skill: null });
    setPendingInitialPrompt("conv_left", { text: "Then the flaky tests", skill: null });

    await sendInitialPromptsNoPageTook("conv_left");

    const posted = postedMessages("conv_left");
    expect(posted).toHaveLength(2);
    expect(posted[0]).toContain("Triage the open bugs");
    expect(posted[1]).toContain("Then the flaky tests");
    expect(consumePendingInitialPrompt("conv_left")).toBeNull();
  });

  it("drops the launch note once it sends, so a failed send's draft doesn't get it back", async () => {
    resetLaunchNotesForTest();
    seedSession("conv_noted");
    setLaunchNote("conv_noted", { stableId: "n1", text: "Watch the alerts", files: [] });
    setPendingInitialPrompt("conv_noted", { text: "Watch the alerts", skill: null });

    await sendInitialPromptsNoPageTook("conv_noted");

    expect(postedMessages("conv_noted")).toHaveLength(1);
    expect(launchNoteFor("conv_noted")).toBeUndefined();
  });

  it("gives the sent message its bubble when no entry for the session is live", async () => {
    seedSession("conv_unlive");
    expect(conversationRegistry.peek("conv_unlive")).toBeUndefined();
    const bubbles: string[] = [];
    const stopWatching = conversationRegistry.subscribe((id) => {
      if (id !== "conv_unlive") return;
      for (const pending of conversationRegistry.peek(id)?.getState().pendingUserMessages ?? []) {
        bubbles.push(JSON.stringify(pending.content));
      }
    });
    setPendingInitialPrompt("conv_unlive", { text: "Summarize the incident", skill: null });

    await sendInitialPromptsNoPageTook("conv_unlive");

    stopWatching();
    // The bubble is written to the session's entry; a write to an absent entry is dropped.
    expect(bubbles.some((content) => content.includes("Summarize the incident"))).toBe(true);
  });

  it("leaves them for a page that shows the session", async () => {
    seedSession("conv_shown");
    const stopListening = onPendingInitialPrompt("conv_shown", () => {});
    const prompt = { text: "Draft the release notes", skill: null };
    setPendingInitialPrompt("conv_shown", prompt);

    await sendInitialPromptsNoPageTook("conv_shown");

    stopListening();
    expect(postedMessages("conv_shown")).toEqual([]);
    // The page that shows it sends it, and drops the note then.
    expect(consumePendingInitialPrompt("conv_shown")).toEqual(prompt);
  });
});

describe("leaving a session and coming back to it", () => {
  const text = "Summarize the open bugs";

  function pendingOf(id: string): PendingUserMessage[] {
    return conversationRegistry.peek(id)?.getState().pendingUserMessages ?? [];
  }

  function bubblesWith(id: string, needle: string): number {
    return pendingOf(id).filter((p) => JSON.stringify(p.content).includes(needle)).length;
  }

  /** Leave a cold-bound session, send a first message while away, then lose the live stream. */
  async function leaveAfterPosting(id: string, prompt: PendingInitialPrompt): Promise<void> {
    await useChatStore.getState().switchTo(id);
    await useChatStore.getState().switchTo(null);
    setPendingInitialPrompt(id, prompt);
    await sendInitialPromptsNoPageTook(id);
    // The stream ends for good while the person is away: the pump's exit clears its controller.
    conversationRegistry.peek(id)!.setState({ abortController: null });
  }

  it("keeps the sent bubble on return when the stream went down after the message posted", async () => {
    seedSession("conv_return");
    await useChatStore.getState().switchTo("conv_return");
    await useChatStore.getState().switchTo(null);
    setPendingInitialPrompt("conv_return", { text, skill: null });

    await sendInitialPromptsNoPageTook("conv_return");
    // Precondition: the message posted and its bubble waits for the agent's echo.
    expect(pendingOf("conv_return").find((p) => p.posted === true)).toBeDefined();
    conversationRegistry.peek("conv_return")!.setState({ abortController: null });

    await useChatStore.getState().switchTo("conv_return");
    expect(bubblesWith("conv_return", text)).toBe(1);
  });

  it("shows one message when the rebind snapshot already holds the committed item", async () => {
    seedSession("conv_committed");
    await useChatStore.getState().switchTo("conv_committed");
    await useChatStore.getState().switchTo(null);
    setPendingInitialPrompt("conv_committed", { text, skill: null });
    await sendInitialPromptsNoPageTook("conv_committed");
    conversationRegistry.peek("conv_committed")!.setState({ abortController: null });
    // The server stored the message while the person was away.
    seedSession("conv_committed", [userMessage("resp_1", text)]);

    await useChatStore.getState().switchTo("conv_committed");

    expect(bubblesWith("conv_committed", text)).toBe(0);
    const committed = conversationRegistry
      .peek("conv_committed")!
      .getState()
      .blocks.filter((b) => b.type === "user_message" && JSON.stringify(b.content).includes(text));
    expect(committed).toHaveLength(1);
  });

  it("shows one bubble when the rebind's pending input has the carried bubble's id but other content", async () => {
    seedSession("conv_twin");
    await leaveAfterPosting("conv_twin", { text, skill: null });
    // The posted bubble carries the server's pending id, which the server stored with other content.
    conversationRegistry.peek("conv_twin")!.setState((s) => ({
      pendingUserMessages: s.pendingUserMessages.map((p) => ({ ...p, pendingId: "pin_twin" })),
    }));
    seedPendingInputs("conv_twin", [
      { pending_id: "pin_twin", content: [{ type: "input_text", text: `${text}.` }] },
    ]);

    await useChatStore.getState().switchTo("conv_twin");

    expect(bubblesWith("conv_twin", text)).toBe(1);
  });

  it("does not carry a posted skill bubble across the rebind", async () => {
    seedSession("conv_skill");
    await leaveAfterPosting("conv_skill", {
      text: "/summarize bugs",
      skill: { name: "summarize", args: "bugs" },
    });
    expect(pendingOf("conv_skill").find((p) => p.posted === true)).toBeDefined();

    await useChatStore.getState().switchTo("conv_skill");

    expect(bubblesWith("conv_skill", "/summarize bugs")).toBe(0);
  });
});
