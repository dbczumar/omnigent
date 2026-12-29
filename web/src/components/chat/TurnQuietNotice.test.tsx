import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RenderItem } from "@/lib/renderItems";
import {
  LATE_REPLY_GRACE_MS,
  TURN_QUIET_AFTER_S,
  TurnQuietNotice,
  turnQuietNoticeText,
} from "./TurnQuietNotice";

const reply: RenderItem = { kind: "text", itemId: "m1", text: "Done.", final: true };
const tool = (state: "input-available" | "output-available" | "no-output"): RenderItem => ({
  kind: "tool",
  itemId: "fc_1",
  execution: {
    name: "omni_task_record",
    arguments: {},
    argsSummary: "",
    callId: "c_1",
    agentName: "omni",
    executedBy: "server",
    output: state === "input-available" ? null : "ok",
  },
  output: state === "input-available" ? null : "ok",
  state,
  startedAt: null,
  duration: undefined,
});

describe("turnQuietNoticeText", () => {
  it("says a finished turn ended without a reply only when nothing explains it", () => {
    const settled = { live: false, lifecycle: "completed" as const, quietForS: 0 };
    expect(turnQuietNoticeText({ ...settled, items: [tool("output-available")] })).toBe(
      "This turn ended without a reply.",
    );
    expect(
      turnQuietNoticeText({ ...settled, items: [tool("output-available"), reply] }),
    ).toBeNull();
    const error: RenderItem = {
      kind: "error",
      itemId: "e1",
      message: "The model is unavailable.",
      source: "execution",
      code: "x",
    };
    expect(turnQuietNoticeText({ ...settled, items: [error] })).toBeNull();
    // A tool call with no result gets the "stopped before finishing" line instead.
    expect(
      turnQuietNoticeText({
        ...settled,
        items: [tool("no-output")],
      }),
    ).toBeNull();
    // A failed or interrupted turn has its own line.
    expect(
      turnQuietNoticeText({
        ...settled,
        lifecycle: "cancelled",
        items: [tool("output-available")],
      }),
    ).toBeNull();
  });

  it("waits out a just-ended turn's late items before saying it had no reply", () => {
    const settled = {
      live: false,
      lifecycle: "completed" as const,
      quietForS: 0,
      items: [tool("output-available")],
    };
    expect(turnQuietNoticeText({ ...settled, endedAgoMs: 0 })).toBeNull();
    expect(turnQuietNoticeText({ ...settled, endedAgoMs: LATE_REPLY_GRACE_MS - 1 })).toBeNull();
    expect(turnQuietNoticeText({ ...settled, endedAgoMs: LATE_REPLY_GRACE_MS })).toBe(
      "This turn ended without a reply.",
    );
    // A turn loaded already ended has all its items.
    expect(turnQuietNoticeText({ ...settled, endedAgoMs: null })).toBe(
      "This turn ended without a reply.",
    );
  });

  it("names what a quiet live turn is waiting on", () => {
    const live = { live: true, lifecycle: "streaming" as const };
    expect(
      turnQuietNoticeText({
        ...live,
        items: [tool("input-available")],
        quietForS: TURN_QUIET_AFTER_S - 1,
      }),
    ).toBeNull();
    expect(
      turnQuietNoticeText({ ...live, items: [tool("input-available")], quietForS: 65 }),
    ).toMatch(/^Still waiting on Omni task record · /);
    expect(turnQuietNoticeText({ ...live, items: [reply], quietForS: 65 })).toMatch(
      /^Still running, nothing new for /,
    );
  });
});

describe("TurnQuietNotice", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("appears once a live turn has been quiet for a while, and clears when it moves", () => {
    const { rerender } = render(<TurnQuietNotice items={[reply]} live lifecycle="streaming" />);
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
    act(() => vi.advanceTimersByTime((TURN_QUIET_AFTER_S + 5) * 1000));
    expect(screen.getByTestId("turn-quiet-notice").textContent).toMatch(/^Still running/);

    rerender(
      <TurnQuietNotice items={[reply, tool("input-available")]} live lifecycle="streaming" />,
    );
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
  });
  it("counts text that is still streaming in as something new", () => {
    const streaming = (text: string): RenderItem => ({
      kind: "text",
      itemId: null,
      text,
      final: false,
    });
    const { rerender } = render(
      <TurnQuietNotice items={[streaming("Look")]} live lifecycle="streaming" />,
    );
    for (let n = 1; n <= 8; n++) {
      act(() => vi.advanceTimersByTime(5_000));
      rerender(
        <TurnQuietNotice
          items={[streaming("Look" + "ing".repeat(n))]}
          live
          lifecycle="streaming"
        />,
      );
    }
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
  });

  it("starts counting from when a settled turn goes live again, not from its old reply", () => {
    const { rerender } = render(
      <TurnQuietNotice items={[reply]} live={false} lifecycle="completed" />,
    );
    act(() => vi.advanceTimersByTime(20 * 60 * 1000));
    rerender(<TurnQuietNotice items={[reply]} live lifecycle="completed" />);
    act(() => vi.advanceTimersByTime(5_000));
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
    act(() => vi.advanceTimersByTime(TURN_QUIET_AFTER_S * 1000));
    expect(screen.getByTestId("turn-quiet-notice").textContent).toMatch(/^Still running/);
  });

  it("holds the empty-turn line while the reply can still arrive, then shows it if none did", () => {
    const endedAt = Date.now();
    const { rerender } = render(
      <TurnQuietNotice
        items={[tool("output-available")]}
        live={false}
        lifecycle="completed"
        endedAt={endedAt}
      />,
    );
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
    act(() => vi.advanceTimersByTime(LATE_REPLY_GRACE_MS - 1_000));
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
    act(() => vi.advanceTimersByTime(1_000));
    expect(screen.getByTestId("turn-quiet-notice").textContent).toBe(
      "This turn ended without a reply.",
    );
    // A reply that lands late still clears it.
    rerender(
      <TurnQuietNotice
        items={[tool("output-available"), reply]}
        live={false}
        lifecycle="completed"
        endedAt={endedAt}
      />,
    );
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
  });

  it("never shows the empty-turn line when the reply lands within the grace", () => {
    const endedAt = Date.now();
    const { rerender } = render(
      <TurnQuietNotice
        items={[tool("output-available")]}
        live={false}
        lifecycle="completed"
        endedAt={endedAt}
      />,
    );
    act(() => vi.advanceTimersByTime(3_000));
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
    rerender(
      <TurnQuietNotice
        items={[tool("output-available"), reply]}
        live={false}
        lifecycle="completed"
        endedAt={endedAt}
      />,
    );
    act(() => vi.advanceTimersByTime(LATE_REPLY_GRACE_MS));
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
  });

  it("still shows the empty-turn line when the grace timer fires a little early", () => {
    const endedAt = Date.now();
    render(
      <TurnQuietNotice
        items={[tool("output-available")]}
        live={false}
        lifecycle="completed"
        endedAt={endedAt}
      />,
    );
    // The timer fires while the wall clock still reads 1 ms short of the grace.
    vi.spyOn(Date, "now").mockReturnValueOnce(endedAt + LATE_REPLY_GRACE_MS - 1);
    act(() => vi.advanceTimersByTime(LATE_REPLY_GRACE_MS));
    expect(screen.queryByTestId("turn-quiet-notice")).toBeNull();
    act(() => vi.advanceTimersByTime(1));
    expect(screen.getByTestId("turn-quiet-notice").textContent).toBe(
      "This turn ended without a reply.",
    );
  });
});
