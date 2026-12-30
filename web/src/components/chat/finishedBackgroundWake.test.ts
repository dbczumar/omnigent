import { describe, expect, it } from "vitest";
import { isFinishedBackgroundWakeBubble } from "@/components/chat/finishedBackgroundWake";
import { BRIDGE_WAKE_TRANSCRIPT_ITEMS } from "@/components/chat/finishedBackgroundWake.fixture";
import { itemsToBlocks } from "@/lib/itemsToBlocks";
import { buildBubbles, type Bubble } from "@/lib/renderItems";

const wakeText = (status: string, summary: string) =>
  `<task-notification>\n<task-id>bx1</task-id>\n<status>${status}</status>\n<summary>${summary}</summary>\n</task-notification>`;

// Built through the same pipeline the app uses, so the predicate sees the marker block that
// `itemsToBlocks` produces from a `<task-notification>` record.
function userBubble(text: string, extra: Partial<Bubble> = {}): Bubble {
  const [bubble] = buildBubbles(
    itemsToBlocks([
      {
        id: "u1",
        response_id: "resp_u1",
        type: "message",
        role: "user",
        status: "completed",
        content: [{ type: "input_text", text }],
      },
    ] as unknown as Parameters<typeof itemsToBlocks>[0]),
    null,
  );
  return { ...bubble!, ...extra } as Bubble;
}

describe("isFinishedBackgroundWakeBubble", () => {
  it("hides the row for a completed background task", () => {
    const bubble = userBubble(
      wakeText("completed", 'Background command "Run triage" completed (exit code 0)'),
    );
    expect(isFinishedBackgroundWakeBubble(bubble)).toBe(true);
  });

  it("keeps the row for a failed or killed background task", () => {
    for (const [status, summary] of [
      ["failed", 'Background command "Run triage" failed (exit code 1)'],
      ["killed", 'Background command "Run triage" was stopped'],
    ] as const) {
      expect(isFinishedBackgroundWakeBubble(userBubble(wakeText(status, summary)))).toBe(false);
    }
  });

  it("keeps a server-sent message even when its text matches the marker", () => {
    const text = wakeText("completed", 'Background command "Run triage" completed (exit code 0)');
    expect(isFinishedBackgroundWakeBubble(userBubble(text, { createdBy: "someone" }))).toBe(false);
    expect(isFinishedBackgroundWakeBubble(userBubble(text, { origin: "session_message" }))).toBe(
      false,
    );
  });

  it("ignores assistant bubbles", () => {
    const bubble = { kind: "assistant", itemId: "a1", content: [] } as unknown as Bubble;
    expect(isFinishedBackgroundWakeBubble(bubble)).toBe(false);
  });
});

describe("side chat pipeline", () => {
  it("drops the wake row from the bridge's transcript output and keeps both answers", () => {
    const bubbles = buildBubbles(itemsToBlocks(BRIDGE_WAKE_TRANSCRIPT_ITEMS), null);
    const visible = bubbles.filter((bubble) => !isFinishedBackgroundWakeBubble(bubble));
    const rendered = JSON.stringify(visible);
    expect(rendered).not.toContain("Background command");
    expect(rendered).toContain("Meanwhile I'll write the project.");
    expect(rendered).toContain("The CLI and its tests are done.");
    expect(visible.filter((bubble) => bubble.kind === "user")).toHaveLength(1);
  });
});
