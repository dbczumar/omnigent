// An agent automation's run prompt in the chat: a quiet run line, not the person's bubble.
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it } from "vitest";
import type { Bubble } from "@/lib/renderItems";
import { AUTOMATION_CONTEXT_NOTE } from "@/lib/systemMessage";
import { BubbleView } from "./chatBubbleParts";

// Mirrors agent_run_brief in omni_agents/automations.py, as systemMessage.test.ts does.
const BRIEF_CLOSING = [
  "Finish your final reply with exactly one of these:",
  "- If it was quick and nothing needs tracking (a question answered, an alert that resolved itself, a change approved as is), one line:",
  "  OUTCOME: <what you did, in one short sentence>",
  "- If it needs follow-up work that should be tracked, a task title line, then a short description on the lines after it:",
  "  TASK: <short task title>",
  "  PRIORITY: <urgent, high, medium or low>, a line to add only when what it found makes the level obvious, such as an outage",
  "  <what needs doing and where it stands>",
  "The server files the task on your board for you; don't file it yourself.",
  "- If you couldn't do the check at all (its service or tools were still unreachable after the wait), one line instead, and no task:",
  "  NOT CHECKED: <which service, and what failed>",
  "In journal notes and these lines, say what you did or found, not that a session started.",
  "If this check went through items that can come up again (a pull request, a ticket, a message), name each one it finished on a line of its own, closed or answered ones included, with its link:",
  "  HANDLED: <its link>",
  "Later runs skip the items named this way.",
  "If what you handled belongs to something that can come up again (an incident, a thread, an issue or a pull request), name it on a line before the OUTCOME or TASK line:",
  "  THREAD: <its id or link>",
  "A repeat of it is then added to the open task instead of making a new one. Without a THREAD line, a task with the same title as this automation's open one is added to that one.",
  "</omni-agent-automation>",
].join("\n");

function agentRunBrief(quotedName: string): string {
  return (
    `<omni-agent-automation>\nYou are handling this automation (${quotedName}) as yourself, ` +
    "the agent. Handle what it found. Do not post into anyone's chat with you.\n" +
    BRIEF_CLOSING
  );
}

function userBubble(text: string): Bubble {
  return {
    kind: "user",
    itemId: "run_prompt",
    content: [{ type: "input_text", text }],
    createdAtS: 1_700_000_000,
  };
}

function renderBubble(bubble: Bubble) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <BubbleView bubble={bubble} isLastAssistant={false} />
    </QueryClientProvider>,
  );
}

afterEach(cleanup);

describe("an agent automation's run prompt", () => {
  it("shows a continue-mode run as a run line, not a user bubble", () => {
    const prompt = "Go through the open review queue and summarize anything new.";
    renderBubble(
      userBubble(`${prompt}\n\n${agentRunBrief("'Review sweep'")}\n\n${AUTOMATION_CONTEXT_NOTE}`),
    );
    const line = screen.getByTestId("automation-run-line");
    expect(line).toHaveTextContent("Automation run · Review sweep");
    // A long name is clipped to one line, so its full text shows on hover; the time stays whole.
    const name = screen.getByTitle(/^Automation run · Review sweep · /);
    expect(name).toHaveTextContent(/^Automation run · Review sweep$/);
    expect(name.nextElementSibling).toHaveTextContent(/^· \S/);
    expect(line.closest("[data-message-id]")).toHaveAttribute("data-message-id", "run_prompt");
    expect(screen.queryByTestId("user-message-body")).toBeNull();
    expect(screen.queryByText(prompt)).toBeNull();

    fireEvent.click(screen.getByRole("button", { expanded: false }));
    expect(screen.getByText(prompt)).toBeInTheDocument();
    expect(screen.queryByText(/omni-agent-automation/)).toBeNull();
  });

  it("leaves a person's message that quotes a lookalike block in their bubble", () => {
    renderBubble(
      userBubble("Show me this:\n\n<omni-agent-automation>\nhello\n</omni-agent-automation>"),
    );
    expect(screen.queryByTestId("automation-run-line")).toBeNull();
    expect(screen.getByTestId("user-message-body")).toBeInTheDocument();
  });
});
