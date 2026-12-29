import { afterEach, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import { AgentChatTitle, agentScopeLabel } from "./AgentChatTitle";

afterEach(cleanup);

it("calls an agent the viewer owns private, and names the owner of one shared with them", () => {
  expect(agentScopeLabel({ access: "owner", owner: "me@example.com" })).toBe("private to you");
  expect(agentScopeLabel({ access: undefined, owner: null })).toBe("private to you");
  expect(agentScopeLabel({ access: "manager", owner: "ana@example.com" })).toBe(
    "shared with you by ana@example.com",
  );
  expect(agentScopeLabel({ access: "editor", owner: null })).toBe("shared with you");
});

it("shows just the truncating name when compact, as in a phone header", () => {
  const agent = {
    id: "a1",
    name: "Trip agent",
    description: "Tracks a trip",
    access: "owner",
    owner: "me@example.com",
    icon: null,
  } as unknown as OmniAgent;
  render(<AgentChatTitle agent={agent} compact />);
  const title = screen.getByTestId("agent-chat-title");
  expect(title).toHaveTextContent(/^Trip agent$/);
  expect(screen.getByText("Trip agent")).toHaveClass("truncate");
  cleanup();
  render(<AgentChatTitle agent={agent} />);
  expect(screen.getByTestId("agent-chat-title")).toHaveTextContent(
    "Trip agent· Tracks a trip · private to you",
  );
});

it("leads with the agent's avatar, left to the header's orb on wide windows", () => {
  const agent = {
    id: "a1",
    name: "Chad",
    description: "",
    access: "owner",
    owner: "me@example.com",
    icon: "pip",
  } as unknown as OmniAgent;
  // The avatar's inline display would beat a class on it, so its wrapper hides it.
  render(<AgentChatTitle agent={agent} />);
  const icon = screen.getByTestId("agent-chat-title-icon");
  expect(icon).toHaveClass("md:hidden");
  expect(icon.querySelector("[data-pixel-avatar]")).not.toBeNull();
  cleanup();
  render(<AgentChatTitle agent={agent} compact />);
  expect(screen.getByTestId("agent-chat-title-icon")).not.toHaveClass("md:hidden");
});
