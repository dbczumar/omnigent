import { expect, it } from "vitest";
import { agentScopeLabel } from "./AgentChatTitle";

it("calls an agent the viewer owns private, and names the owner of one shared with them", () => {
  expect(agentScopeLabel({ access: "owner", owner: "me@example.com" })).toBe("private to you");
  expect(agentScopeLabel({ access: undefined, owner: null })).toBe("private to you");
  expect(agentScopeLabel({ access: "manager", owner: "ana@example.com" })).toBe(
    "shared with you by ana@example.com",
  );
  expect(agentScopeLabel({ access: "editor", owner: null })).toBe("shared with you");
});
