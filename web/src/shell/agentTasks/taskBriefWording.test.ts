import { describe, expect, it } from "vitest";

import { currentBriefWording } from "./taskBriefWording";

describe("currentBriefWording", () => {
  it.each([
    [
      "0 of 2 milestones done. Next: “Draft the plan”.",
      "0 of 2 sub-tasks done. Next: “Draft the plan”.",
    ],
    ["1 of 1 milestone done.", "1 of 1 sub-task done."],
    [
      "0 of 3 milestones done. Next: a milestone on another board.",
      "0 of 3 sub-tasks done. Next: a sub-task on another board.",
    ],
    ["Stuck on “Ship it”. 2 of 4 milestones done.", "Stuck on “Ship it”. 2 of 4 sub-tasks done."],
    ["Done with 2 of 3 milestones finished.", "Done with 2 of 3 sub-tasks finished."],
    ["Done: 1 milestone finished.", "Done: 1 sub-task finished."],
    ["Done: all 5 milestones finished.", "Done: all 5 sub-tasks finished."],
    [
      "Question on a milestone on another board: Which milestone first?",
      "Question on a sub-task on another board: Which milestone first?",
    ],
  ])("rewords the brief %j the server used to write", (legacy, current) => {
    expect(currentBriefWording(legacy)).toBe(current);
  });

  it("keeps a title's own words, even when they say milestone", () => {
    expect(currentBriefWording("0 of 2 milestones done. Next: “Pick a milestone”.")).toBe(
      "0 of 2 sub-tasks done. Next: “Pick a milestone”.",
    );
  });

  it.each([
    "We hit the first milestone today.",
    "0 of 2 sub-tasks done. Next: “Draft the plan”.",
    "Question on “Pick a milestone”: which one?",
    "Done: 2 milestones finished, more to come.",
  ])("leaves %j as written", (text) => {
    expect(currentBriefWording(text)).toBe(text);
  });
});
