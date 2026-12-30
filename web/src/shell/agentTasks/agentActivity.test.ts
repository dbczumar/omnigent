import { describe, expect, it } from "vitest";
import type { ScheduledTask } from "@/lib/scheduledTasksApi";
import {
  checkedAgeLabel,
  isWatchAutomation,
  startedAgoLabel,
  watchesOfAgent,
  watchSourceOf,
} from "./agentActivity";

const NOW_MS = Date.UTC(2026, 11, 30, 12, 0, 0);
const NOW_S = NOW_MS / 1000;

const GMAIL = "This automation watches Gmail and starts one Omnigent session for each new email.";

function task(overrides: Partial<ScheduledTask>): ScheduledTask {
  return {
    id: "t",
    name: "t",
    prompt: "Do the thing.",
    sessionMode: "new",
    ...overrides,
  } as ScheduledTask;
}

describe("checkedAgeLabel", () => {
  it("shows the short age of the last check", () => {
    expect(checkedAgeLabel(NOW_S - 120, NOW_MS)).toBe("2m");
    expect(checkedAgeLabel(NOW_S - 3 * 3600, NOW_MS)).toBe("3h");
  });

  it("shows nothing before the first check", () => {
    expect(checkedAgeLabel(null, NOW_MS)).toBeNull();
    expect(checkedAgeLabel(undefined, NOW_MS)).toBeNull();
  });
});

describe("startedAgoLabel", () => {
  it("reads a start time as a plain phrase", () => {
    expect(startedAgoLabel(NOW_MS - 30_000, NOW_MS)).toBe("just now");
    expect(startedAgoLabel(NOW_MS - 12 * 60_000, NOW_MS)).toBe("12 min ago");
    expect(startedAgoLabel(NOW_MS - 3 * 3_600_000, NOW_MS)).toBe("3 h ago");
    expect(startedAgoLabel(NOW_MS - 2 * 86_400_000, NOW_MS)).toBe("2 d ago");
  });
});

describe("watches", () => {
  it("counts an automation from a trigger template that continues one session", () => {
    expect(isWatchAutomation(task({ prompt: GMAIL, sessionMode: "continue" }))).toBe(true);
    expect(isWatchAutomation(task({ prompt: GMAIL, sessionMode: "new" }))).toBe(false);
    expect(isWatchAutomation(task({ prompt: "Plain prompt.", sessionMode: "continue" }))).toBe(
      false,
    );
  });

  it("keeps only the watches aimed at the agent's board", () => {
    const mine = task({ id: "mine", prompt: GMAIL, sessionMode: "continue", omniAgentId: "b" });
    const other = task({ id: "other", prompt: GMAIL, sessionMode: "continue", omniAgentId: "x" });
    expect(watchesOfAgent("b", [mine, other]).map((t) => t.id)).toEqual(["mine"]);
  });

  it("finds the source template a watch reads", () => {
    expect(watchSourceOf(task({ prompt: GMAIL }))?.source).toBe("gmail");
    expect(watchSourceOf(task({ prompt: "Plain prompt." }))).toBeNull();
  });
});
