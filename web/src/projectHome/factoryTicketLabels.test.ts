import { describe, expect, it } from "vitest";

import {
  LATEST_UPDATE_MAX_CHARS,
  SLACK_THREAD_LABEL,
  VIA_SLACK_LABEL,
  briefForViewer,
  latestUpdateMayBeCut,
  plainBrief,
  questionForViewer,
  slackSource,
  splitAskContext,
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

  it("drops a viewer address that starts a sentence after a sentence end", () => {
    expect(
      questionForViewer(
        "Nothing has been merged or pushed. @ann@example.com Do you approve merging …?",
        "ann@example.com",
      ),
    ).toBe("Nothing has been merged or pushed. Do you approve merging …?");
    expect(questionForViewer("Nothing pushed. @ada.l@example.com, do you approve?", me)).toBe(
      "Nothing pushed. Do you approve?",
    );
    expect(
      questionForViewer("Nothing pushed. @ada.l@example.com and @bob@example.com, which?", me),
    ).toBe("Nothing pushed. You and @bob@example.com, which?");
  });

  it("drops a viewer address that starts a line", () => {
    expect(questionForViewer("Pushed the branch.\n@ada.l@example.com Which color?", me)).toBe(
      "Pushed the branch.\nWhich color?",
    );
    expect(questionForViewer("Status\n@ada.l@example.com: which color?", me)).toBe(
      "Status\nWhich color?",
    );
  });

  it("keeps a mid-sentence reference as you", () => {
    expect(questionForViewer("Pick the color assigned to @ada.l@example.com.", me)).toBe(
      "Pick the color assigned to you.",
    );
    expect(questionForViewer("Pushed. Ask @ada.l@example.com Which color?", me)).toBe(
      "Pushed. Ask you Which color?",
    );
    expect(questionForViewer("Done. @ada.l@example.com.", me)).toBe("Done. You.");
  });

  it("reads a sentence-start mention before a lowercase verb as its subject", () => {
    expect(questionForViewer("CI failed. @ada.l@example.com reverted the config.", me)).toBe(
      "CI failed. You reverted the config.",
    );
    expect(questionForViewer("Blocked. @ada.l@example.com, reverted the config?", me)).toBe(
      "Blocked. Reverted the config?",
    );
  });

  it("reads a sentence-start annotation or dash after the mention as its subject", () => {
    expect(questionForViewer("Review:\n@ada.l@example.com (design)", me)).toBe(
      "Review:\nYou (design)",
    );
    expect(questionForViewer("Blocked.\n@ada.l@example.com — which?", me)).toBe(
      "Blocked.\nYou — which?",
    );
    expect(questionForViewer("@ada.l@example.com (design)", me)).toBe("You (design)");
  });

  it("keeps a mid-sentence mention before a lowercase word as you", () => {
    expect(questionForViewer("Pick the one @ada.l@example.com reverted.", me)).toBe(
      "Pick the one you reverted.",
    );
  });

  it("does not start a sentence after an abbreviation's period", () => {
    expect(questionForViewer("Pick one. e.g. @ada.l@example.com For the mock?", me)).toBe(
      "Pick one. e.g. you For the mock?",
    );
    expect(questionForViewer("Pick one. @ada.l@example.com For the mock?", me)).toBe(
      "Pick one. For the mock?",
    );
  });

  it("leaves a mention inside backticks as written after a sentence end", () => {
    expect(questionForViewer("Nothing pushed. `@ada.l@example.com Which?`", me)).toBe(
      "Nothing pushed. `@ada.l@example.com Which?`",
    );
  });

  it("keeps a sentence-start address as its subject when address is false", () => {
    expect(
      questionForViewer("Nothing pushed. @ada.l@example.com approved the plan.", me, {
        address: false,
      }),
    ).toBe("Nothing pushed. You approved the plan.");
  });
});

describe("questionForViewer in a list", () => {
  const me = "ada.l@example.com";

  it("reads a mention that starts a list item as the start of a sentence", () => {
    expect(questionForViewer("Done:\n- @ada.l@example.com reverted it", me)).toBe(
      "Done:\n- You reverted it",
    );
    expect(
      questionForViewer("- @ada.l@example.com Approve?\n1. @ada.l@example.com, ship?", me),
    ).toBe("- Approve?\n1. Ship?");
    expect(questionForViewer("Done:\n- see @ada.l@example.com", me)).toBe("Done:\n- see you");
    // At the text's start too, a list item reads as text mid-way does.
    expect(questionForViewer("- @ada.l@example.com reverted it", me)).toBe("- You reverted it");
    expect(questionForViewer("- @ada.l@example.com Approve?", me)).toBe("- Approve?");
  });

  it("never leaves a list item empty by dropping its address", () => {
    expect(questionForViewer("- @ada.l@example.com", me)).toBe("- You");
    expect(questionForViewer("- @ada.l@example.com,\n- Ship?", me)).toBe("- You,\n- Ship?");
    expect(questionForViewer("Asks:\n1. @ada.l@example.com:\n2. Ship?", me)).toBe(
      "Asks:\n1. You:\n2. Ship?",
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

  it("reads a status line shown under an open ask as its subject, not an address", () => {
    expect(briefForViewer("Blocked. @ada.l@example.com reverted the config.", me)).toBe(
      "Blocked. You reverted the config.",
    );
    expect(briefForViewer("Waiting.\n@ada.l@example.com (design) reviewing", me)).toBe(
      "Waiting.\nYou (design) reviewing",
    );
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

describe("plainBrief", () => {
  const me = "ada.l@example.com";
  const fileLink = "/v1/projects/p1/files/f1/content";
  const cutOff = (brief: string) => plainBrief(brief, { cut: true });

  it("shows a link as its label, an app file's link too", () => {
    expect(plainBrief(`Wrote the notes. [notes.md](${fileLink})`)).toBe(
      "Wrote the notes. notes.md",
    );
    expect(plainBrief("Read [the guide](https://example.com/guide_(v2)) first.")).toBe(
      "Read the guide first.",
    );
  });

  it("leaves an image out", () => {
    expect(plainBrief("Charted it ![the chart](chart.png) below.")).toBe("Charted it below.");
  });

  it("leaves out a linked image, such as a badge, whole or cut off", () => {
    expect(plainBrief("CI is green [![build](https://ci/badge.svg)](https://ci/run/1) now")).toBe(
      "CI is green now",
    );
    expect(cutOff("CI is green [![build](https://ci/badge.svg)](https://ci/ru")).toBe(
      "CI is green",
    );
    expect(cutOff("CI is green [![build](https://ci/bad")).toBe("CI is green");
  });

  it("shows a link the length cap cut off, in its label, address or title, as its label", () => {
    expect(cutOff("Wrote it. [notes.md](/v1/projects/p1/fi")).toBe("Wrote it. notes.md");
    expect(cutOff("Wrote it. ![chart](/v1/projects/p1/fi")).toBe("Wrote it.");
    expect(cutOff("Wrote it. [notes.m")).toBe("Wrote it. notes.m");
    expect(cutOff('Wrote it. [notes.md](/v1/projects/p1/files/f1/content "Ti')).toBe(
      "Wrote it. notes.md",
    );
  });

  it("leaves a link inside code as code, even when the code is cut off", () => {
    expect(cutOff("Ran `foo[x](bar")).toBe("Ran foo[x](bar");
    expect(cutOff("Ran `foo[x](bar` then [notes.md](/v1/projects/p1/fi")).toBe(
      "Ran foo[x](bar then notes.md",
    );
    expect(cutOff("Ran:\n\n```sh\nmake [x](y")).toBe("Ran: make [x](y");
  });

  it("leaves brackets and backticks as written in a brief that wasn't cut", () => {
    for (const brief of [
      "Fixed the bug in items[0]",
      "See [1]",
      "Status: [WIP]",
      "Press the ` key",
      "Wrote it. [notes.md](/v1/projects/p1/fi",
    ])
      expect(plainBrief(brief)).toBe(brief);
    // Even a cut brief keeps whole brackets that open no link.
    for (const brief of ["Fixed the bug in items[0]", "See [1]", "Status: [WIP]"])
      expect(cutOff(brief)).toBe(brief);
  });

  it("knows a latest update the server may have cut by its length in code points", () => {
    expect(latestUpdateMayBeCut("x".repeat(LATEST_UPDATE_MAX_CHARS - 1))).toBe(false);
    expect(latestUpdateMayBeCut("x".repeat(LATEST_UPDATE_MAX_CHARS))).toBe(true);
    expect(latestUpdateMayBeCut("😀".repeat(LATEST_UPDATE_MAX_CHARS - 1))).toBe(false);
  });

  it("reads a list and its lines as one line", () => {
    expect(plainBrief(`Wrote the notes. [notes.md](${fileLink})\n- step one\n- step two`)).toBe(
      "Wrote the notes. notes.md · step one · step two",
    );
    expect(plainBrief("Done:\n\n1. Fixed it.\n2. Pushed it.")).toBe("Done: Fixed it. Pushed it.");
  });

  it("shows code and emphasis as their text, a code block readable", () => {
    expect(plainBrief("Ran `make test` and it **passed**, _mostly_.")).toBe(
      "Ran make test and it passed, mostly.",
    );
    expect(plainBrief("Ran:\n\n```sh\nmake test\n```")).toBe("Ran: make test");
  });

  it("keeps a bare URL or path as written", () => {
    expect(plainBrief("Opened https://example.com/pull/12_a for review.")).toBe(
      "Opened https://example.com/pull/12_a for review.",
    );
    expect(plainBrief("See https://x.com/_foo_/bar and https://x.com/a/__init__.py.")).toBe(
      "See https://x.com/_foo_/bar and https://x.com/a/__init__.py.",
    );
    expect(plainBrief("Edited src/pkg/__init__.py and **src/a/b**, _not/this_.")).toBe(
      "Edited src/pkg/__init__.py and src/a/b, not/this.",
    );
    expect(plainBrief("Moved ~~old/path~~ gone, see <https://x.com/_a_/b>.")).toBe(
      "Moved old/path gone, see https://x.com/_a_/b.",
    );
    expect(plainBrief("| a/b | c |")).toBe("a/b · c");
    const marks = String.fromCharCode(0xe000) + String.fromCharCode(0xe001);
    expect(plainBrief(`See${marks}0${marks} https://x.com/a_b_c`)).toBe("See0 https://x.com/a_b_c");
  });

  it("reads the viewer's mentions as briefForViewer does, code left as written", () => {
    const brief = (text: string, address = true) =>
      plainBrief(briefForViewer(text, me, { address }));
    expect(brief(`Nothing pushed. @ada.l@example.com Approve [the plan](${fileLink})?`)).toBe(
      "Nothing pushed. Approve the plan?",
    );
    expect(brief("Question: @ada.l@example.com which `color`?")).toBe("Question: Which color?");
    expect(brief("CI failed.\n- @ada.l@example.com reverted it", false)).toBe(
      "CI failed. You reverted it",
    );
    expect(brief("Two asks:\n- @ada.l@example.com Approve it?\n2. @ada.l@example.com, ship?")).toBe(
      "Two asks: Approve it? Ship?",
    );
    expect(brief("Ran `@ada.l@example.com` as the user.", false)).toBe(
      "Ran @ada.l@example.com as the user.",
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

describe("splitAskContext", () => {
  it("keeps the question and moves Waiting and Meanwhile to the context", () => {
    expect(
      splitAskContext(
        "Which day trip: Sintra, Cascais or Evora? Waiting: the final plan. Meanwhile: writing the tests.",
      ),
    ).toEqual({
      question: "Which day trip: Sintra, Cascais or Evora?",
      context: "Waiting: the final plan. Meanwhile: writing the tests.",
    });
    expect(splitAskContext("OK to merge?\nMeanwhile: drafting the notes.")).toEqual({
      question: "OK to merge?",
      context: "Meanwhile: drafting the notes.",
    });
  });

  it("leaves an ask without context, or with nothing but context, whole", () => {
    expect(splitAskContext("Which color?")).toEqual({ question: "Which color?", context: null });
    expect(splitAskContext("Waiting: your call.")).toEqual({
      question: "Waiting: your call.",
      context: null,
    });
    // Only the labels followed by a colon and a space start the context.
    expect(splitAskContext("Is Waiting:x a valid key?")).toEqual({
      question: "Is Waiting:x a valid key?",
      context: null,
    });
  });

  it("leaves a label inside code in the question", () => {
    expect(splitAskContext("Why does `x Waiting: y` fail? Waiting: the fix.")).toEqual({
      question: "Why does `x Waiting: y` fail?",
      context: "Waiting: the fix.",
    });
  });
});
