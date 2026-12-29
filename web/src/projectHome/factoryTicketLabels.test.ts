import { describe, expect, it } from "vitest";

import {
  SLACK_THREAD_LABEL,
  VIA_SLACK_LABEL,
  briefForViewer,
  questionForViewer,
  slackSource,
} from "./factoryTicketLabels";

describe("questionForViewer", () => {
  const me = "ada.l@example.com";

  it("drops the viewer's leading @address and capitalizes the sentence", () => {
    expect(questionForViewer("@ada.l@example.com which color?", me)).toBe("Which color?");
    expect(questionForViewer("@Ada.L@example.com: Which color?", me)).toBe("Which color?");
  });

  it("reads the viewer's other mentions as you, keeping a closing period", () => {
    expect(
      questionForViewer("Can @ada.l@example.com confirm? It's for @ada.l@example.com.", me),
    ).toBe("Can you confirm? It's for you.");
  });

  it("leaves other people's mentions and longer look-alike addresses alone", () => {
    expect(questionForViewer("@bob@example.com Which color?", me)).toBe(
      "@bob@example.com Which color?",
    );
    expect(questionForViewer("@ada.l@example.com.au Which?", me)).toBe(
      "@ada.l@example.com.au Which?",
    );
    expect(questionForViewer("@ada.l@example.com Which?", null)).toBe("@ada.l@example.com Which?");
  });

  it("keeps a leading mention that isn't an address as the sentence's subject", () => {
    expect(questionForViewer("@ada.l@example.com and @bob@example.com, which color?", me)).toBe(
      "You and @bob@example.com, which color?",
    );
    expect(questionForViewer("@ada.l@example.com approved the plan.", me, { address: false })).toBe(
      "You approved the plan.",
    );
  });

  it("leaves code as written", () => {
    expect(questionForViewer("Run `git log --author=@ada.l@example.com`?", me)).toBe(
      "Run `git log --author=@ada.l@example.com`?",
    );
  });
});

describe("briefForViewer", () => {
  const me = "ada.l@example.com";

  it("reads the question in a question brief as addressed to the viewer", () => {
    expect(briefForViewer("Question: @ada.l@example.com which color?", me)).toBe(
      "Question: Which color?",
    );
    expect(
      briefForViewer("Question on “Pick: a color”: @ada.l@example.com Which?", me, {
        address: false,
      }),
    ).toBe("Question on “Pick: a color”: Which?");
    expect(briefForViewer("Question on “Say “hi” now”: @ada.l@example.com Which?", me)).toBe(
      "Question on “Say “hi” now”: Which?",
    );
    expect(
      briefForViewer("Question on a sub-task on another board: @ada.l@example.com Which?", me),
    ).toBe("Question on a sub-task on another board: Which?");
  });

  it("reads any other brief as a status line", () => {
    expect(briefForViewer("@ada.l@example.com approved the plan.", me, { address: false })).toBe(
      "You approved the plan.",
    );
    expect(briefForViewer("Question: @bob@example.com Which?", me)).toBe(
      "Question: @bob@example.com Which?",
    );
  });
});

describe("slackSource", () => {
  const via = { key: VIA_SLACK_LABEL, value: "slack" };
  it("is null for a task not filed from Slack", () => {
    expect(slackSource([{ key: SLACK_THREAD_LABEL, value: "https://x.test/p1" }])).toBeNull();
    expect(slackSource([{ ...via, removed: true }])).toBeNull();
  });
  it("links only a thread that's an https link", () => {
    expect(slackSource([via])).toEqual({ threadUrl: null });
    expect(slackSource([via, { key: SLACK_THREAD_LABEL, value: " https://x.test/p1 " }])).toEqual({
      threadUrl: "https://x.test/p1",
    });
    for (const value of ["javascript:alert(1)", "http://x.test/p1", ""]) {
      expect(slackSource([via, { key: SLACK_THREAD_LABEL, value }])).toEqual({ threadUrl: null });
    }
  });
});
