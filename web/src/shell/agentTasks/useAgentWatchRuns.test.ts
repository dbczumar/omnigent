import { describe, expect, it } from "vitest";
import type { ScheduledTask, ScheduledTaskRun } from "@/lib/scheduledTasksApi";
import { watchFiledTasksOf } from "@/shell/agentTasks/agentActivity";
import { readWatchRunsSince } from "@/shell/agentTasks/useAgentWatchRuns";

const NOW_S = 1_800_000_000;

const filedRun = (id: string, agoS: number) =>
  ({
    scheduledAt: NOW_S - agoS,
    agentTicket: { id, added: false, projectId: "b", number: 1, title: id },
  }) as unknown as ScheduledTaskRun;

const watch = {
  id: "w",
  name: "Inbound mail",
  omniAgentId: "b",
  sessionMode: "continue",
  prompt: "This automation watches Gmail and starts one Omnigent session for each new email.",
} as unknown as ScheduledTask;

/** Pages of runs, newest first, as the runs endpoint returns them. */
function pagedReader(pages: ScheduledTaskRun[][]) {
  const cursors: (string | null)[] = [];
  const readPage = async (after: string | null) => {
    cursors.push(after);
    const index = after === null ? 0 : Number(after);
    const runs = pages[index] ?? [];
    const next = index + 1 < pages.length ? String(index + 1) : null;
    return { runs, nextCursor: next };
  };
  return { readPage, cursors };
}

describe("readWatchRunsSince", () => {
  it("keeps a line for a task filed before the first page", async () => {
    const recent = Array.from({ length: 3 }, (_, i) => filedRun(`recent-${i}`, 60 * (i + 1)));
    const { readPage, cursors } = pagedReader([recent, [filedRun("old", 86_400)]]);
    const runs = await readWatchRunsSince(readPage, NOW_S - 86_400 - 1);
    const lines = watchFiledTasksOf([watch], [runs]);
    expect(cursors).toEqual([null, "1"]);
    expect(lines.map((line) => line.ticketId)).toContain("old");
  });

  it("stops at the page that reaches the oldest loaded time", async () => {
    const { readPage, cursors } = pagedReader([
      [filedRun("a", 60)],
      [filedRun("b", 3600)],
      [filedRun("c", 7200)],
    ]);
    await readWatchRunsSince(readPage, NOW_S - 3600);
    expect(cursors).toEqual([null, "1"]);
  });

  it("reads only the first page with no oldest loaded time", async () => {
    const { readPage, cursors } = pagedReader([[filedRun("a", 60)], [filedRun("b", 3600)]]);
    const runs = await readWatchRunsSince(readPage, null);
    expect(cursors).toEqual([null]);
    expect(runs).toHaveLength(1);
  });

  it("reads at most the page limit", async () => {
    const pages = Array.from({ length: 6 }, (_, i) => [filedRun(`p${i}`, 60 * (i + 1) * 1000)]);
    const { readPage, cursors } = pagedReader(pages);
    await readWatchRunsSince(readPage, 0, 3);
    expect(cursors).toEqual([null, "1", "2"]);
  });
});
