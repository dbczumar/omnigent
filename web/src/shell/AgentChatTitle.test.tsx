import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { OmniAgent } from "@/lib/omniAgentsApi";
import type * as RenameAgentModule from "@/components/omniAgents/useRenameAgent";
import { AgentChatTitle, agentScopeLabel } from "./AgentChatTitle";

const rename = vi.hoisted(() => vi.fn());

vi.mock("@/components/omniAgents/useRenameAgent", async (importOriginal) => ({
  ...(await importOriginal<typeof RenameAgentModule>()),
  useRenameAgent: () => ({ mutate: rename, isPending: false }),
}));

beforeEach(() => rename.mockReset());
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

const tripAgent = {
  id: "a1",
  name: "Trip agent",
  description: "Tracks a trip",
  access: "owner",
  owner: "me@example.com",
  icon: null,
} as unknown as OmniAgent;

it("renames the agent from a click on its name, as a session's title does", () => {
  render(
    <TooltipProvider>
      <AgentChatTitle agent={tripAgent} renamable />
    </TooltipProvider>,
  );
  fireEvent.click(screen.getByTestId("agent-chat-title-name"));
  const input = screen.getByTestId("agent-chat-title-input");
  fireEvent.change(input, { target: { value: " Travel " } });
  fireEvent.keyDown(input, { key: "Enter" });

  expect(rename).toHaveBeenCalledWith({ agent: tripAgent, name: "Travel" });
  expect(screen.getByTestId("agent-chat-title-name")).toBeTruthy();
});

it("leaves the name unchanged when the edit is cancelled or keeps it", () => {
  render(
    <TooltipProvider>
      <AgentChatTitle agent={tripAgent} renamable />
    </TooltipProvider>,
  );
  fireEvent.click(screen.getByTestId("agent-chat-title-name"));
  fireEvent.keyDown(screen.getByTestId("agent-chat-title-input"), { key: "Escape" });
  fireEvent.click(screen.getByTestId("agent-chat-title-name"));
  fireEvent.keyDown(screen.getByTestId("agent-chat-title-input"), { key: "Enter" });
  expect(rename).not.toHaveBeenCalled();
});

it("shows a plain name where the viewer can't rename the agent", () => {
  render(<AgentChatTitle agent={tripAgent} />);
  expect(screen.queryByTestId("agent-chat-title-name")).toBeNull();
});
