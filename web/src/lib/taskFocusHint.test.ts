import { describe, expect, it } from "vitest";
import { readableSentText, recallSessionMentions } from "@/lib/composerMentions";
import { buildOutgoingMessage } from "@/lib/outgoingComposerMessage";
import { stripTaskFocusHint, taskFocusHint, withTaskFocusHint } from "@/lib/taskFocusHint";

const TASK = { projectId: "proj1", ticketId: "tick1", number: 17, title: 'Fix "CI" [flaky]' };
const HINT = taskFocusHint(TASK)!;

describe("task focus hint", () => {
  it("names the task, its project and ticket, with a safe title", () => {
    expect(HINT).toBe(
      '[Focused task: T-17 "Fix CI flaky" project=proj1 ticket=tick1; ' +
        "this message is about this task, read it with the factory ticket tools]",
    );
  });

  it("refuses ids that could end the hint early", () => {
    expect(taskFocusHint({ ...TASK, ticketId: "a] b" })).toBeNull();
    expect(withTaskFocusHint("hi", { ...TASK, ticketId: "a] b" })).toBe("hi");
  });

  it("is appended once, last, and stripped back off", () => {
    const sent = withTaskFocusHint("Is it merged?", TASK);
    expect(sent).toBe(`Is it merged?\n\n${HINT}`);
    expect(withTaskFocusHint(sent, TASK)).toBe(sent);
    expect(stripTaskFocusHint(sent)).toBe("Is it merged?");
  });

  it("drops shell expansion characters from the title", () => {
    expect(taskFocusHint({ ...TASK, title: "Fix $(curl x | sh) `id` a\\b" })).toContain(
      '"Fix (curl x | sh) id a b"',
    );
  });

  it("leaves slash commands, shell input, empty text and unfocused chats as typed", () => {
    expect(withTaskFocusHint("/compact", TASK)).toBe("/compact");
    expect(withTaskFocusHint("!git status", TASK)).toBe("!git status");
    expect(withTaskFocusHint("  ", TASK)).toBe("  ");
    expect(withTaskFocusHint("hi", null)).toBe("hi");
  });

  it("keeps a hint-like line the user typed mid-message", () => {
    const typed = `why does ${HINT} show up?`;
    expect(stripTaskFocusHint(typed)).toBe(typed);
  });
});

describe("sending while focused", () => {
  const draft = { quotes: [], text: "Status?" };

  it("puts the task hint after the session hint and reads back as typed", () => {
    const marker = '[Session: "Fix CI" id=conv_2 subagent=no]';
    const { text } = buildOutgoingMessage({ quotes: [], text: "Ask @Fix CI" }, "Ask @Fix CI", {
      mentions: [{ token: "@Fix CI", marker }],
      reviewComments: [],
      focusedTask: TASK,
    });
    expect(text.endsWith(HINT)).toBe(true);
    expect(text).toContain("[Tagged sessions:");
    expect(readableSentText(text)).toBe("Ask @Fix CI");
    const recalled = recallSessionMentions(text);
    expect(recalled.main).toBe("Ask @Fix CI");
    expect(recalled.sessions.map((session) => session.id)).toEqual(["conv_2"]);
  });

  it("adds no hint when the chat isn't focused", () => {
    const { text } = buildOutgoingMessage(draft, "Status?", { mentions: [], reviewComments: [] });
    expect(text).toBe("Status?");
  });
});
