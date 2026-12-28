import { describe, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  filterOptions,
  groupTasks,
  NO_PROJECT,
} from "@/pages/globalTasks/taskGrouping";

function task(id: string, overrides: Partial<GlobalTask> = {}): GlobalTask {
  return {
    id,
    number: 1,
    project_id: "p-a",
    project_name: "Alpha",
    title: id,
    latest_update: "",
    stage: { id: "in_progress", name: "Working", is_complete: false, outcome: null },
    state: "in_progress",
    canceled: false,
    requested_by: "a@example.com",
    owner_id: null,
    agent: null,
    target_date: null,
    created_at: 100,
    updated_at: 100,
    ask: null,
    needs_you: false,
    needs_human: null,
    mine: true,
    stuck: false,
    ...overrides,
  };
}

describe("taskGrouping", () => {
  it("keeps Needs you on top under any grouping and filter", () => {
    const tasks = [
      task("plain"),
      task("asked", { needs_you: true, project_id: "p-b", project_name: "Beta" }),
      task("other", { project_id: "p-b", project_name: "Beta" }),
    ];
    const filtered = applyTaskFilters(tasks, { ...EMPTY_TASK_FILTERS, project: ["p-b"] });
    for (const groupBy of ["state", "project", "agent"] as const) {
      const groups = groupTasks(filtered, groupBy);
      expect(groups.needsYou.map((t) => t.id)).toEqual(["asked"]);
      expect(groups.active.flatMap((g) => g.tasks.map((t) => t.id))).toEqual(["other"]);
    }
  });

  it("orders by stuck, then nearest target date, then oldest", () => {
    const groups = groupTasks(
      [
        task("late", { target_date: "2027-02-01" }),
        task("none-old", { created_at: 1 }),
        task("soon", { target_date: "2027-01-01" }),
        task("stuck", { stuck: true }),
        task("none-new", { created_at: 50 }),
      ],
      "state",
    );
    expect(groups.active[0].tasks.map((t) => t.id)).toEqual([
      "stuck",
      "soon",
      "late",
      "none-old",
      "none-new",
    ]);
  });

  it("always offers No project and counts each choice", () => {
    const options = filterOptions([
      task("a"),
      task("b"),
      task("c", { project_id: "p-b", project_name: "Beta" }),
    ]);
    expect(options.project).toEqual([
      { value: "p-a", label: "Alpha", count: 2 },
      { value: "p-b", label: "Beta", count: 1 },
      { value: NO_PROJECT, label: "No project", count: 0 },
    ]);
  });
});
