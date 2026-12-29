import { describe, expect, it } from "vitest";

import { questionForViewer } from "./factoryTicketLabels";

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
