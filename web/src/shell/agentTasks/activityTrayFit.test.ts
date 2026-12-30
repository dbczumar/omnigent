import { describe, expect, it } from "vitest";
import type { GlobalTask } from "@/lib/globalTasksApi";
import {
  type ActivityTrayMeasurements,
  activityTrayWidth,
  fitActivityTray,
  newestStartedFirst,
} from "./activityTrayFit";

function measurements(overrides: Partial<ActivityTrayMeasurements>): ActivityTrayMeasurements {
  return {
    available: 1000,
    gap: 6,
    tasks: [],
    sources: [],
    watching: 90,
    more: 70,
    taskMin: 72,
    ...overrides,
  };
}

describe("activityTrayWidth", () => {
  it("adds the gap between each pair of chips", () => {
    expect(activityTrayWidth([], 6)).toBe(0);
    expect(activityTrayWidth([100], 6)).toBe(100);
    expect(activityTrayWidth([100, 50, 25], 6)).toBe(187);
  });
});

describe("fitActivityTray", () => {
  it("shows every chip when they all fit", () => {
    const fit = fitActivityTray(
      measurements({ available: 500, tasks: [200, 150], sources: [60, 60] }),
      false,
    );
    expect(fit).toEqual({ shownTasks: 2, tasksMerged: false, sourcesMerged: false });
  });

  it("counts an exact fit as fitting", () => {
    const fit = fitActivityTray(
      measurements({ available: 206, tasks: [100], sources: [100] }),
      false,
    );
    expect(fit.sourcesMerged).toBe(false);
  });

  it("pays only the gaps between the chips a sources-only row shows", () => {
    // 3 × 100 + 2 gaps = 312: an exact fit, with no gap for an empty task group.
    expect(
      fitActivityTray(measurements({ available: 312, sources: [100, 100, 100] }), false),
    ).toEqual({ shownTasks: 0, tasksMerged: false, sourcesMerged: false });
    expect(
      fitActivityTray(measurements({ available: 311, sources: [100, 100, 100] }), false),
    ).toEqual({ shownTasks: 0, tasksMerged: false, sourcesMerged: true });
  });

  it("merges the sources before any task goes into +N more", () => {
    // 200 + 150 + 6 + 90 + 6 = 452: both tasks fit beside "Watching 3".
    const fit = fitActivityTray(
      measurements({ available: 460, tasks: [200, 150], sources: [120, 120, 120] }),
      false,
    );
    expect(fit).toEqual({ shownTasks: 2, tasksMerged: false, sourcesMerged: true });
  });

  it("puts the tasks that don't fit into +N more, keeping the first ones", () => {
    // Two tasks, +N more and Watching: 200 + 200 + 70 + 90 + 3 gaps = 578.
    const fit = fitActivityTray(
      measurements({
        available: 600,
        tasks: [200, 200, 200, 200, 200],
        sources: [120, 120],
      }),
      false,
    );
    expect(fit).toEqual({ shownTasks: 2, tasksMerged: false, sourcesMerged: true });
  });

  it("keeps a single source as its own chip", () => {
    const fit = fitActivityTray(
      measurements({ available: 400, tasks: [200, 200, 200], sources: [100] }),
      false,
    );
    // 200 + 70 + 100 + 2 gaps = 382.
    expect(fit).toEqual({ shownTasks: 1, tasksMerged: false, sourcesMerged: false });
  });

  it("truncates one task to its minimum before folding every task away", () => {
    // 72 + 70 + 90 + 2 gaps = 244, but a whole 200px task doesn't fit.
    const fit = fitActivityTray(
      measurements({ available: 250, tasks: [200, 200], sources: [120, 120] }),
      false,
    );
    expect(fit).toEqual({ shownTasks: 1, tasksMerged: false, sourcesMerged: true });
  });

  it("folds every task into one chip when not even a truncated task fits", () => {
    const fit = fitActivityTray(
      measurements({ available: 200, tasks: [200, 200], sources: [120, 120] }),
      false,
    );
    expect(fit).toEqual({ shownTasks: 0, tasksMerged: true, sourcesMerged: true });
  });

  it("never merges a lone task or source, which truncates in place", () => {
    expect(fitActivityTray(measurements({ available: 50, tasks: [300] }), false)).toEqual({
      shownTasks: 1,
      tasksMerged: false,
      sourcesMerged: false,
    });
    expect(fitActivityTray(measurements({ available: 50, sources: [300] }), true)).toEqual({
      shownTasks: 0,
      tasksMerged: false,
      sourcesMerged: false,
    });
    expect(
      fitActivityTray(measurements({ available: 100, tasks: [300], sources: [90] }), false),
    ).toEqual({ shownTasks: 1, tasksMerged: false, sourcesMerged: false });
  });

  it("on a phone goes straight from every chip to N running and Watching N", () => {
    const roomy = fitActivityTray(
      measurements({ available: 358, tasks: [100, 100], sources: [70] }),
      true,
    );
    expect(roomy).toEqual({ shownTasks: 2, tasksMerged: false, sourcesMerged: false });
    // Merging the sources alone would make room, but a phone row is just the two counts.
    const full = fitActivityTray(
      measurements({ available: 358, tasks: [150, 150], sources: [120, 120] }),
      true,
    );
    expect(full).toEqual({ shownTasks: 0, tasksMerged: true, sourcesMerged: true });
  });

  it("on a phone keeps one task chip beside the merged sources", () => {
    const fit = fitActivityTray(
      measurements({ available: 358, tasks: [150], sources: [200, 200] }),
      true,
    );
    expect(fit).toEqual({ shownTasks: 1, tasksMerged: false, sourcesMerged: true });
  });
});

describe("newestStartedFirst", () => {
  const row = (id: string, created: number, moved?: number | null) =>
    ({ id, created_at: created, last_moved_at: moved }) as GlobalTask;

  it("orders by when each task last moved, newest first, falling back to its creation", () => {
    const ordered = newestStartedFirst([
      row("old", 100, 200),
      row("new", 100, 900),
      row("unmoved", 500, null),
    ]);
    expect(ordered.map((task) => task.id)).toEqual(["new", "unmoved", "old"]);
  });

  it("keeps the list's order for a tie", () => {
    const ordered = newestStartedFirst([row("a", 1, 5), row("b", 1, 5), row("c", 1, 5)]);
    expect(ordered.map((task) => task.id)).toEqual(["a", "b", "c"]);
  });
});
