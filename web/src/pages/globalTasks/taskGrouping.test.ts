import { describe, expect, it } from "vitest";

import type { GlobalTask } from "@/lib/globalTasksApi";
import {
  applyTaskFilters,
  compareTasks,
  EMPTY_TASK_FILTERS,
  filterOptions,
  groupTasks,
  isOverdue,
  NO_PROJECT,
  TASK_SORT_OPTIONS,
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

  // Each task's priority, target date, and when it was filed and last moved.
  const mixed = () => [
    task("low-new", { priority: "low", created_at: 40, updated_at: 900 }),
    task("none-recent", { created_at: 10, updated_at: 800 }),
    task("high-old", { priority: "high", created_at: 30, updated_at: 100 }),
    task("urgent", { priority: "urgent", created_at: 20, updated_at: 200 }),
    task("high-recent", {
      priority: "high",
      created_at: 50,
      updated_at: 500,
      target_date: "2027-02-01",
    }),
    task("medium-soon", {
      priority: "medium",
      created_at: 60,
      updated_at: 300,
      target_date: "2027-01-01",
    }),
  ];
  const order = (groups: ReturnType<typeof groupTasks>) =>
    groups.active.flatMap((group) => group.tasks.map((t) => t.id));

  it("orders by priority, then the most recently moved, by default and by priority", () => {
    expect(order(groupTasks(mixed(), "project"))).toEqual([
      "urgent",
      "high-recent",
      "high-old",
      "medium-soon",
      "low-new",
      "none-recent",
    ]);
    expect(order(groupTasks(mixed(), "project", "default"))).toEqual(
      order(groupTasks(mixed(), "project")),
    );
    expect(order(groupTasks(mixed(), "project", "priority"))).toEqual(
      order(groupTasks(mixed(), "project")),
    );
  });

  it.each([
    ["updated", ["low-new", "none-recent", "high-recent", "medium-soon", "urgent", "high-old"]],
    ["created", ["medium-soon", "high-recent", "low-new", "high-old", "urgent", "none-recent"]],
    ["target", ["medium-soon", "high-recent", "urgent", "high-old", "low-new", "none-recent"]],
  ] as const)("sorts by %s", (sort, expected) => {
    expect(order(groupTasks(mixed(), "project", sort))).toEqual(expected);
  });

  it("puts what waits on you first only by default", () => {
    const tasks = [
      task("plain", { priority: "urgent", updated_at: 900, created_at: 900 }),
      task("asked", { needs_you: true, updated_at: 1, created_at: 1 }),
    ];
    for (const option of TASK_SORT_OPTIONS) {
      const sorted = [...tasks].sort((a, b) => compareTasks(a, b, option.value));
      expect(sorted.map((t) => t.id)).toEqual(
        option.value === "default" ? ["asked", "plain"] : ["plain", "asked"],
      );
    }
  });

  it("lists Done most recently finished first, whatever the sort", () => {
    const done = { state: "done" as const };
    const tasks = [
      task("done-first", { ...done, priority: "urgent", updated_at: 100, created_at: 300 }),
      task("done-last", { ...done, updated_at: 300, created_at: 100 }),
      task("done-middle", { ...done, priority: "high", updated_at: 200, created_at: 200 }),
    ];
    for (const sort of TASK_SORT_OPTIONS.map((option) => option.value)) {
      expect(groupTasks(tasks, "state", sort).done.map((t) => t.id)).toEqual([
        "done-last",
        "done-middle",
        "done-first",
      ]);
    }
  });

  it("groups a flagged task as Stuck, whether or not it has started", () => {
    const groups = groupTasks(
      [
        task("working"),
        task("never-started", { started: false, stuck: true }),
        task("stalled", { stuck: true }),
        task("waiting", { started: false }),
      ],
      "state",
    );
    expect(groups.active.map((group) => [group.title, group.tasks.map((t) => t.id)])).toEqual([
      ["Stuck", ["never-started", "stalled"]],
      ["In progress", ["working"]],
      ["Not started", ["waiting"]],
    ]);
    const options = filterOptions([task("never-started", { started: false, stuck: true })], {
      doneOpen: false,
    });
    expect(options.state.map((option) => option.label)).toEqual(["Stuck"]);
  });

  it("sets tasks nobody has picked up apart from those in progress", () => {
    const tasks = [
      task("working"),
      task("waiting", { started: false }),
      task("older-server"),
      task("finished", { state: "done", started: true }),
      task("dropped", { state: "done", canceled: true }),
    ];
    const groups = groupTasks(tasks, "state");
    expect(groups.active.map((g) => [g.title, g.tasks.map((t) => t.id)])).toEqual([
      ["In progress", ["working", "older-server"]],
      ["Not started", ["waiting"]],
    ]);
    const options = filterOptions(tasks, { doneOpen: false }).state;
    expect(options.map((option) => [option.label, option.count])).toEqual([
      ["Canceled", 1],
      ["Done", 1],
      ["In progress", 2],
      ["Not started", 1],
    ]);
    // Done leaves canceled tasks out, as the Done heading's count does.
    const done = options.find((option) => option.label === "Done")!.value;
    const finished = applyTaskFilters(tasks, { ...EMPTY_TASK_FILTERS, state: [done] });
    expect(finished.map((t) => t.id)).toEqual(["finished"]);
    const notStarted = options.find((option) => option.label === "Not started")!.value;
    const filtered = applyTaskFilters(tasks, { ...EMPTY_TASK_FILTERS, state: [notStarted] });
    expect(filtered.map((t) => t.id)).toEqual(["waiting"]);
  });

  it("always offers No project and counts each choice", () => {
    const options = filterOptions(
      [task("a"), task("b"), task("c", { project_id: "p-b", project_name: "Beta" })],
      { doneOpen: false },
    );
    expect(options.project).toEqual([
      { value: "p-a", label: "Alpha", count: 2 },
      { value: "p-b", label: "Beta", count: 1 },
      { value: NO_PROJECT, label: "No project", count: 0 },
    ]);
  });

  it("counts done tasks only while Done is unfolded, but always offers their choices", () => {
    const tasks = [
      task("a", { agent: "Reviewer" }),
      task("b", { agent: "Reviewer", state: "done" }),
      task("c", { agent: "Tester", state: "done", canceled: true }),
      // Still waiting on the viewer, so it's listed under Needs you rather than folded.
      task("d", { agent: "Reviewer", state: "done", needs_you: true }),
    ];
    const counts = (doneOpen: boolean) => {
      const { agent, project } = filterOptions(tasks, { doneOpen });
      return [...agent, ...project].map(({ label, count }) => [label, count]);
    };
    expect(counts(false)).toEqual([
      ["Reviewer", 2],
      ["Tester", 0],
      ["Alpha", 2],
      ["No project", 0],
    ]);
    expect(counts(true)).toEqual([
      ["Reviewer", 3],
      ["Tester", 1],
      ["Alpha", 4],
      ["No project", 0],
    ]);
  });

  it("files an agent's own tasks under the agent and no project", () => {
    const omni = task("o", {
      project_id: "p-omni",
      project_name: "Omni",
      agent: "Omni",
      agent_id: "p-omni",
      agent_builtin: "omni",
    });
    const options = filterOptions([omni, task("r", { agent: "Reviewer" }), task("u")], {
      doneOpen: false,
    });
    expect(options.project).toEqual([
      { value: "p-a", label: "Alpha", count: 2 },
      { value: NO_PROJECT, label: "No project", count: 1 },
    ]);
    expect(options.agent.map((option) => option.label)).toEqual(["Omni", "Reviewer", "Unassigned"]);
    const onlyOmni = applyTaskFilters([omni, task("u")], {
      ...EMPTY_TASK_FILTERS,
      agent: ["agent:p-omni"],
    });
    expect(onlyOmni.map((t) => t.id)).toEqual(["o"]);
  });

  it("flags only unfinished tasks whose target date has passed", () => {
    const today = "2027-01-10";
    expect(isOverdue(task("a", { target_date: "2027-01-09" }), today)).toBe(true);
    expect(isOverdue(task("b", { target_date: "2027-01-10" }), today)).toBe(false);
    expect(isOverdue(task("c"), today)).toBe(false);
    expect(isOverdue(task("d", { target_date: "2027-01-01", state: "done" }), today)).toBe(false);
  });
});
