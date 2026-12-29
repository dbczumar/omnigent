import { describe, expect, it } from "vitest";
import { agentThreadSettingsPath } from "./AppShell";

describe("agentThreadSettingsPath", () => {
  it("links an agent thread to its agent's settings", () => {
    expect(agentThreadSettingsPath({ omni_agent_thread: "a 1" })).toBe("/agents/a%201/settings");
  });
  it("is undefined for other chats", () => {
    expect(agentThreadSettingsPath({ other: "x" })).toBeUndefined();
    expect(agentThreadSettingsPath(undefined)).toBeUndefined();
  });
});
