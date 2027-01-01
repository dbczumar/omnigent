import { describe, expect, it } from "vitest";

import { currentBriefWording } from "./taskBriefWording";

describe("currentBriefWording", () => {
  it.each([
    "0 of 2 sub-tasks done. Next: “Draft the plan”.",
    "1 of 1 sub-task done.",
    "Stuck on “Ship it”. 2 of 4 sub-tasks done.",
    "Done: all 5 sub-tasks finished.",
    "We hit the first milestone today.",
    "Question on “Pick a milestone”: which one?",
    "",
  ])("returns server-supplied brief %j verbatim without prose regex rewriting", (text) => {
    expect(currentBriefWording(text)).toBe(text);
  });
});
