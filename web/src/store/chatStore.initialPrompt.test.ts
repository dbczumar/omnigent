import type * as IdentityModule from "@/lib/identity";
import { describe, expect, it, vi } from "vitest";
import {
  consumePendingInitialPrompt,
  onPendingInitialPrompt,
  sendInitialPromptsNoPageTook,
  setPendingInitialPrompt,
} from "./chatStore";
import { fetchMock, seedSession } from "./chatStore.testHarness";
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
