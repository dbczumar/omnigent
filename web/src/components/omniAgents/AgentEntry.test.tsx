import { describe, expect, it } from "vitest";
import { agentEntryLine } from "./AgentEntry";

const ACTIVITY = { merged_prs: 7, tasks_done: 12, since: 0, summary: "7 PRs merged this month" };

describe("agentEntryLine", () => {
  it("names the owner and Managers, with the viewer as you, then the activity", () => {
    expect(
      agentEntryLine(
        {
          builtin: null,
          owner: "alice.smith@example.com",
          managers: ["me@example.com", "carol.wu@example.com"],
          activity: ACTIVITY,
        },
        "me@example.com",
      ),
    ).toBe("Alice Smith · Managers: you, Carol Wu · 7 PRs merged this month");
  });

  it("says You for the viewer's own agent and skips what's missing", () => {
    expect(
      agentEntryLine({ builtin: null, owner: "me@example.com", managers: [] }, "me@example.com"),
    ).toBe("You");
    expect(agentEntryLine({ builtin: null, owner: null, activity: null }, null)).toBe("");
  });

  it("leaves people off Omni", () => {
    expect(
      agentEntryLine({ builtin: "omni", owner: "me@example.com", activity: ACTIVITY }, null),
    ).toBe("7 PRs merged this month");
  });
});
