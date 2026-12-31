import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { AgentGreeting, AgentNeedsHost } from "./AgentLanding";
import { agentIntro, agentStarters, OMNI_STARTERS } from "./agentStarters";

afterEach(cleanup);

function renderGreeting(onSend = vi.fn(), disabled = false) {
  render(
    <AgentGreeting
      icon={null}
      agentName="Omni"
      heading="What can I take off your plate?"
      intro="intro"
      starters={OMNI_STARTERS}
      disabled={disabled}
      onSend={onSend}
    />,
  );
  return onSend;
}

describe("AgentGreeting", () => {
  it("reads as sentences under the greeting for a capitalized or lowercase description", () => {
    for (const description of ["Tracks a 3-day trip plan.", "tracks a 3-day trip plan"]) {
      render(
        <AgentGreeting
          icon={null}
          agentName="Trip agent"
          heading="What can I take off your plate?"
          intro={agentIntro({ name: "Trip agent", description }, false)}
          starters={[]}
          disabled={false}
          onSend={vi.fn()}
        />,
      );
      const intro = screen.getByText(/^I'm Trip agent\./);
      expect(intro).toHaveTextContent(
        "I'm Trip agent. Tracks a 3-day trip plan. Ask for anything, big or small.",
      );
      expect(intro.textContent).not.toMatch(/, T|\.\./);
      cleanup();
    }
  });

  it("shows the featured starter first, then the rest", () => {
    renderGreeting();
    const cards = screen.getAllByTestId("agent-starter");
    expect(cards.map((card) => card.querySelector(".home-idea-card-title")?.textContent)).toEqual([
      "Find work for me",
      "Catch me up",
      "Land my open PRs",
      "Build a feature",
    ]);
    expect(cards[0]).toHaveClass("agent-starter-featured");
    expect(
      screen.getByRole("heading", { name: "What can I take off your plate?" }),
    ).toBeInTheDocument();
  });

  it("sends the clicked starter", () => {
    const onSend = renderGreeting();
    fireEvent.click(screen.getByRole("button", { name: /Catch me up/ }));
    expect(onSend).toHaveBeenCalledWith(OMNI_STARTERS.find((s) => s.title === "Catch me up"));
  });

  it("disables the starters while a send is in flight", () => {
    const onSend = renderGreeting(vi.fn(), true);
    for (const card of screen.getAllByTestId("agent-starter")) expect(card).toBeDisabled();
    fireEvent.click(screen.getAllByTestId("agent-starter")[0]);
    expect(onSend).not.toHaveBeenCalled();
  });

  it("shows no starter group for an agent without starters", () => {
    render(
      <AgentGreeting
        icon={null}
        agentName="Helper"
        heading="Hi"
        intro="x"
        starters={[]}
        disabled={false}
        onSend={vi.fn()}
      />,
    );
    expect(screen.queryByRole("group")).toBeNull();
  });
});

describe("AgentNeedsHost", () => {
  it("shows the connect steps and waits for a host", () => {
    render(<AgentNeedsHost icon={null} agentName="Omni" instructions={<pre>omnigent host</pre>} />);
    expect(
      screen.getByRole("heading", { name: "Omni needs a computer to work on" }),
    ).toBeInTheDocument();
    expect(screen.getByText("omnigent host")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Waiting for a host…");
  });
});

describe("agent starters", () => {
  it("gives Omni its four starters and other agents none", () => {
    expect(agentStarters("omni")).toHaveLength(4);
    expect(agentStarters(null)).toEqual([]);
  });

  it("names no specific source", () => {
    const text = OMNI_STARTERS.map((s) => `${s.title} ${s.description} ${s.prompt}`).join(" ");
    expect(text).not.toMatch(/\b(gmail|email|github|calendar|drive|inbox)\b/i);
  });

  it("looks for work every 15 minutes, not once a weekday", () => {
    const findWork = OMNI_STARTERS.find((s) => s.title === "Find work for me");
    for (const text of [findWork?.description, findWork?.prompt]) {
      expect(text).toMatch(/^Every 15 minutes, /);
      expect(text).not.toMatch(/weekday|9am/i);
    }
    expect(findWork?.prompt).toContain('automation named "Find work from connected sources"');
  });

  it.each([
    ["your chief of staff", "I'm Omni, your chief of staff. Ask for anything, big or small."],
    [
      "Writes release notes from change lists.",
      "I'm Omni. Writes release notes from change lists. Ask for anything, big or small.",
    ],
    [
      "Writes release notes from change lists",
      "I'm Omni. Writes release notes from change lists. Ask for anything, big or small.",
    ],
    ["watches the deploys.", "I'm Omni. Watches the deploys. Ask for anything, big or small."],
    [
      "writes release notes from change lists",
      "I'm Omni. Writes release notes from change lists. Ask for anything, big or small.",
    ],
    ["a release note writer", "I'm Omni, a release note writer. Ask for anything, big or small."],
    ['says "hi."', 'I\'m Omni. Says "hi." Ask for anything, big or small.'],
    ["does stuff…", "I'm Omni. Does stuff… Ask for anything, big or small."],
    ["  Ships it!  ", "I'm Omni. Ships it! Ask for anything, big or small."],
    ["", "I'm Omni. Ask for anything, big or small."],
    [null, "I'm Omni. Ask for anything, big or small."],
  ])("introduces the agent from the description %j", (description, expected) => {
    expect(agentIntro({ name: "Omni", description }, false)).toBe(expected);
  });

  it("invites starters only when there are some", () => {
    const agent = { name: "Omni", description: "your built-in agent" };
    expect(agentIntro(agent, true)).toMatch(/one of these/);
    expect(agentIntro(agent, false)).not.toMatch(/one of these/);
  });

  it("gives the description its own sentence, however it was typed", () => {
    const name = "UX test nav agent";
    const expected = "I'm UX test nav agent. Tracks x. Ask for anything, big or small.";
    for (const description of [
      "Tracks x.",
      "tracks x",
      "  tracks x..  ",
      "Tracks x",
      "tracks x .",
    ]) {
      expect(agentIntro({ name, description }, false)).toBe(expected);
    }
    expect(agentIntro({ name, description: "Who am I?" }, false)).toBe(
      "I'm UX test nav agent. Who am I? Ask for anything, big or small.",
    );
    expect(agentIntro({ name, description: "  " }, false)).toBe(
      "I'm UX test nav agent. Ask for anything, big or small.",
    );
  });
});
