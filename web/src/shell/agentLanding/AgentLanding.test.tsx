// The agent's empty thread: starter cards send a message, and a host-less agent says what it waits on.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AgentGreeting, AgentNeedsHost } from "./AgentLanding";
import { agentIntro, agentStarters, OMNI_STARTERS } from "./agentStarters";

afterEach(cleanup);

describe("AgentGreeting", () => {
  it("sends the starter the person picks, as their first message", () => {
    const onSend = vi.fn();
    render(
      <AgentGreeting
        icon={null}
        agentName="Omni"
        heading="Omni"
        intro={agentIntro({ name: "Omni" }, true)}
        starters={OMNI_STARTERS}
        disabled={false}
        onSend={onSend}
      />,
    );
    const cards = screen.getAllByTestId("agent-starter");
    expect(cards).toHaveLength(OMNI_STARTERS.length);
    fireEvent.click(cards[1]);
    expect(onSend).toHaveBeenCalledWith(OMNI_STARTERS[1]);
  });

  it("keeps starter cards at the 44px phone touch floor with zero onboarding form", () => {
    const { container } = render(
      <AgentGreeting
        icon={null}
        agentName="Omni"
        heading="Omni"
        intro="Hi."
        starters={OMNI_STARTERS}
        disabled={false}
        onSend={() => {}}
      />,
    );
    for (const card of screen.getAllByTestId("agent-starter")) {
      expect(card.className).toContain("min-h-[44px]");
      expect(card.className).toContain("mobile-touch-target");
    }
    expect(container.querySelector("form, input, select, textarea")).toBeNull();
  });

  it("disables the starters while a message can't be sent", () => {
    render(
      <AgentGreeting
        icon={null}
        agentName="Omni"
        heading="Omni"
        intro="Hi."
        starters={OMNI_STARTERS}
        disabled
        onSend={() => {}}
      />,
    );
    for (const card of screen.getAllByTestId("agent-starter")) {
      expect((card as HTMLButtonElement).disabled).toBe(true);
    }
  });

  it("shows no starter group for an agent without starters", () => {
    render(
      <AgentGreeting
        icon={null}
        agentName="Writer"
        heading="Writer"
        intro="Hi."
        starters={agentStarters("custom")}
        disabled={false}
        onSend={() => {}}
      />,
    );
    expect(screen.queryByTestId("agent-starter")).toBeNull();
  });
});

describe("AgentNeedsHost", () => {
  it("says the agent is waiting for a host, with the steps to connect one", () => {
    render(<AgentNeedsHost icon={null} agentName="Omni" instructions={<p>Step one</p>} />);
    expect(screen.getByTestId("agent-landing-no-host").textContent).toContain(
      "Omni needs a computer to work on",
    );
    expect(screen.getByText("Waiting for a host…")).toBeTruthy();
    expect(screen.getByText("Step one")).toBeTruthy();
  });
});

describe("agentIntro", () => {
  it("names the agent and invites any request", () => {
    expect(agentIntro({ name: "Omni" }, false)).toBe("I'm Omni. Ask for anything, big or small.");
    expect(agentIntro({ name: "Omni" }, true)).toContain("or start with one of these.");
  });
});
