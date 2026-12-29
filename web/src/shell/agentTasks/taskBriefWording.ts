/**
 * A task's progress brief in today's words. Briefs the server wrote before a task's
 * children were called sub-tasks stay stored until the task next changes, so the exact
 * shapes it wrote are reworded on display; anything a person wrote is left as it is.
 */

const OTHER_BOARD_OLD = "a milestone on another board";
const OTHER_BOARD = "a sub-task on another board";
const TITLE = "(“.*”|a milestone on another board)";

function subtasks(count: string): string {
  return count === "1" ? "1 sub-task" : `${count} sub-tasks`;
}

/** A title slot: a quoted title stays as it is; only the other-board stand-in is reworded. */
function titleSlot(slot: string): string {
  return slot === OTHER_BOARD_OLD ? OTHER_BOARD : slot;
}

const LEGACY_BRIEFS: readonly [RegExp, (groups: string[], rest: string) => string][] = [
  [
    new RegExp(`^(\\d+) of (\\d+) milestones? done\\. Next: ${TITLE}\\.$`, "s"),
    ([done, total, next]) => `${done} of ${subtasks(total)} done. Next: ${titleSlot(next)}.`,
  ],
  [/^(\d+) of (\d+) milestones? done\.$/, ([done, total]) => `${done} of ${subtasks(total)} done.`],
  [
    new RegExp(`^Stuck on ${TITLE}\\. (\\d+) of (\\d+) milestones? done\\.$`, "s"),
    ([on, done, total]) => `Stuck on ${titleSlot(on)}. ${done} of ${subtasks(total)} done.`,
  ],
  [
    /^Done with (\d+) of (\d+) milestones? finished\.$/,
    ([done, total]) => `Done with ${done} of ${subtasks(total)} finished.`,
  ],
  [/^Done: 1 milestone finished\.$/, () => "Done: 1 sub-task finished."],
  [
    /^Done: all (\d+) milestones finished\.$/,
    ([total]) => `Done: all ${total} sub-tasks finished.`,
  ],
  // Only the prefix names the sub-task; the question after it is someone's own words.
  [
    /^Question on a milestone on another board: /s,
    (_, rest) => `Question on ${OTHER_BOARD}: ${rest}`,
  ],
];

export function currentBriefWording(text: string): string {
  for (const [pattern, reword] of LEGACY_BRIEFS) {
    const match = pattern.exec(text);
    if (match) return reword(match.slice(1), text.slice(match[0].length));
  }
  return text;
}
