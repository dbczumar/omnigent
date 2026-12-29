import { describe, expect, it } from "vitest";
import { agentEntryLine } from "./AgentEntry";

describe("agentEntryLine", () => {
  it("names the owner and Managers, with the viewer as you", () => {
    expect(
      agentEntryLine(
        {
          builtin: null,
          owner: "alice.smith@example.com",
          managers: ["me@example.com", "carol.wu@example.com"],
        },
        "me@example.com",
      ),
    ).toBe("Alice Smith · Managers: you, Carol Wu");
  });

  it("says You for the viewer's own agent and skips what's missing", () => {
    expect(
      agentEntryLine({ builtin: null, owner: "me@example.com", managers: [] }, "me@example.com"),
    ).toBe("You");
    expect(agentEntryLine({ builtin: null, owner: null }, null)).toBe("");
  });

  it("leaves people off Omni, so its entry is empty", () => {
    expect(agentEntryLine({ builtin: "omni", owner: "me@example.com" }, null)).toBe("");
  });
});
