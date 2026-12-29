import { describe, expect, it } from "vitest";
import type { RenderItem } from "./renderItems";
import {
  TURN_STOP_REASONS,
  turnEndedWithoutReply,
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
