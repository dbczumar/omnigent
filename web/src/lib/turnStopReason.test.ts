import { describe, expect, it } from "vitest";
import type { AnyBlock } from "./blocks";
import type { RenderItem } from "./renderItems";
import {
  newTurnStillStarting,
  TURN_STOP_REASONS,
  turnEndedWithoutReply,
  turnEndedWithReply,
  turnReplyStillSettling,
  turnStopCause,
  turnStoppedHeadline,
} from "./turnStopReason";

function tool(state: Extract<RenderItem, { kind: "tool" }>["state"]): RenderItem {
  return {
    kind: "tool",
    itemId: `tool-${state}`,
    execution: { name: "Bash", arguments: "{}" } as never,
    output: state === "output-available" ? "ok" : null,
    state,
    startedAt: null,
    duration: undefined,
  };
}

const text: RenderItem = { kind: "text", itemId: "t", text: "Done.", final: true };

describe("turnEndedWithoutReply", () => {
  it("is true when the work ends on a tool call that never returned", () => {
    expect(turnEndedWithoutReply([text, tool("output-available"), tool("no-output")])).toBe(true);
  });

  it("looks past trailing reasoning", () => {
    expect(
      turnEndedWithoutReply([
        tool("no-output"),
        { kind: "reasoning", itemId: "r", text: "hm", duration: undefined },
      ]),
    ).toBe(true);
  });

  it("is false for a turn that replied, or whose last tool returned", () => {
    expect(turnEndedWithoutReply([tool("no-output"), text])).toBe(false);
    expect(turnEndedWithoutReply([tool("output-available")])).toBe(false);
    expect(turnEndedWithoutReply([tool("cancelled")])).toBe(false);
    expect(turnEndedWithoutReply([])).toBe(false);
  });
});

describe("turnStopCause", () => {
  it("blames a restart that came after the turn's last work", () => {
    expect(turnStopCause({ lastActivityS: 100, serverStartedAtS: 160 })).toBe("app_restarted");
  });

  it("does not blame a restart long after the turn's last work", () => {
    expect(turnStopCause({ lastActivityS: 100, serverStartedAtS: 100 + 11 * 60 })).toBe("no_reply");
  });

  it("does not blame a restart in the same second as the last work", () => {
    expect(turnStopCause({ lastActivityS: 100, serverStartedAtS: 100.4 })).toBe("no_reply");
  });

  it("does not blame a restart from before the turn", () => {
    expect(turnStopCause({ lastActivityS: 100, serverStartedAtS: 40 })).toBe("no_reply");
    expect(turnStopCause({ lastActivityS: null, serverStartedAtS: 160 })).toBe("no_reply");
  });

  it("names a lost computer from its failure code", () => {
    expect(
      turnStopCause({ lastActivityS: 100, serverStartedAtS: 40, errorCode: "runner_disconnected" }),
    ).toBe("host_offline");
  });
});

describe("wording", () => {
  it("names the agent, and reads plainly without one", () => {
    expect(turnStoppedHeadline("Desk")).toBe("Desk stopped before finishing");
    expect(turnStoppedHeadline(null)).toBe("The agent stopped before finishing");
  });

  it("ends every reason with a period", () => {
    for (const { reason } of Object.values(TURN_STOP_REASONS)) expect(reason).toMatch(/\.$/);
  });
});

describe("turnEndedWithReply", () => {
  const ctx = {} as never;
  const reply = (fields: Record<string, unknown> = {}) =>
    ({ type: "text_done", ctx, fullText: "Done.", hasCodeBlocks: false, ...fields }) as AnyBlock;
  const end = (status: string) =>
    ({ type: "response_end", ctx, status, response: null }) as AnyBlock;
  const reasoning = { type: "reasoning_block", ctx } as unknown as AnyBlock;
  const toolCall = { type: "tool_group", ctx } as unknown as AnyBlock;

  it("is true when the turn finished on the agent's reply", () => {
    expect(turnEndedWithReply([toolCall, reply(), reasoning, end("completed")])).toBe(true);
    expect(turnEndedWithReply([reply({ phase: "final_answer" })])).toBe(true);
  });

  it("is false for a stopped, failed or unfinished turn", () => {
    expect(turnEndedWithReply([])).toBe(false);
    expect(turnEndedWithReply([reply(), end("cancelled")])).toBe(false);
    expect(turnEndedWithReply([reply(), end("failed")])).toBe(false);
    expect(turnEndedWithReply([reply({ interrupted: true }), end("completed")])).toBe(false);
    expect(turnEndedWithReply([reply({ phase: "commentary" }), end("completed")])).toBe(false);
    expect(turnEndedWithReply([reply(), toolCall, end("completed")])).toBe(false);
  });

  it("says a live, uninterrupted reply is still settling, and a stop is not", () => {
    const run = {
      sessionStatus: "idle",
      activeResponse: { state: "streaming" },
      interruptedResponseIds: [],
    };
    const live = { ctx: { itemId: "live:m1", responseId: "turn" } };
    expect(turnReplyStillSettling([reply(live)], run)).toBe(true);
    expect(turnReplyStillSettling([reply(live), end("completed")], run)).toBe(true);
    expect(turnReplyStillSettling([reply({ ...live, previewInterrupted: true })], run)).toBe(false);
    expect(turnReplyStillSettling([reply(live), end("cancelled")], run)).toBe(false);
    expect(turnReplyStillSettling([reply()], run)).toBe(false);
    expect(turnReplyStillSettling([reply(live)], { ...run, sessionStatus: "failed" })).toBe(false);
    expect(
      turnReplyStillSettling([reply(live)], { ...run, activeResponse: { state: "cancelled" } }),
    ).toBe(false);
    expect(
      turnReplyStillSettling([reply(live)], { ...run, interruptedResponseIds: ["turn"] }),
    ).toBe(false);
  });

  it("says a newer message waiting for its turn is still starting, and a stop is not", () => {
    const said = { type: "user_message", ctx, content: [], stableKey: "p0" } as unknown as AnyBlock;
    const reloaded = { type: "user_message", ctx, content: [] } as unknown as AnyBlock;
    const run = {
      sessionStatus: "idle",
      activeResponse: { state: "completed" },
      interruptedResponseIds: [],
      stopRequested: false,
      pendingUserMessages: [],
      failedInputs: [],
    };
    const queued = { ...run, pendingUserMessages: [{ tempId: "p1", pendingId: "pending-1" }] };
    expect(newTurnStillStarting([reply(), end("completed")], queued)).toBe(true);
    expect(newTurnStillStarting([reply(), end("completed"), said, reasoning], run)).toBe(true);
    expect(newTurnStillStarting([reply(), end("completed")], run)).toBe(false);
    expect(newTurnStillStarting([reply(), end("completed"), reloaded], run)).toBe(false);
    const interrupt = {
      ...(said as object),
      content: [{ type: "input_text", text: "[Request interrupted by user]" }],
    } as unknown as AnyBlock;
    expect(newTurnStillStarting([reply(), interrupt], run)).toBe(false);
    expect(newTurnStillStarting([said, reply()], run)).toBe(false);
    expect(newTurnStillStarting([said, end("failed")], run)).toBe(false);
    expect(newTurnStillStarting([said], { ...run, sessionStatus: "failed" })).toBe(false);
    expect(newTurnStillStarting([said], { ...run, stopRequested: true })).toBe(false);
    expect(newTurnStillStarting([], { ...queued, activeResponse: { state: "cancelled" } })).toBe(
      false,
    );
    expect(
      newTurnStillStarting([], { ...queued, failedInputs: [{ pendingId: "pending-1" }] }),
    ).toBe(false);
    const draft = { tempId: "p2", initialDraft: { text: "hi", files: [] } };
    expect(newTurnStillStarting([], { ...run, pendingUserMessages: [draft] })).toBe(false);
  });

  it("is false while a native harness's reply is still a live preview", () => {
    expect(turnEndedWithReply([reply({ ctx: { itemId: "live:m1" } })])).toBe(false);
    expect(turnEndedWithReply([reply({ previewInterrupted: true })])).toBe(false);
  });

  it.each([
    "task_notice",
    "file",
    "compaction",
    "routing_decision",
    "harness_switch",
    "slash_command",
    "terminal_command",
  ])("looks past a %s after the reply", (type) => {
    const after = { type, ctx } as unknown as AnyBlock;
    expect(turnEndedWithReply([reply(), after, end("completed")])).toBe(true);
  });
});
