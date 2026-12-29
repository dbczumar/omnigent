import { describe, expect, it } from "vitest";

import type { GlobalTask, RecoveryAsk } from "@/lib/globalTasksApi";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  filterOptions,
  groupTasks,
  isOverdue,
  NO_CATEGORY,
  NO_PROJECT,
  needsYouItemCount,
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

  it("orders by nearest target date, then oldest", () => {
    const groups = groupTasks(
      [
        task("late", { target_date: "2027-02-01" }),
        task("none-old", { created_at: 1 }),
        task("soon", { target_date: "2027-01-01" }),
        task("none-new", { created_at: 50 }),
      ],
      "project",
    );
    expect(groups.active[0].tasks.map((t) => t.id)).toEqual([
      "soon",
      "late",
      "none-old",
      "none-new",
    ]);
  });

  it("has no Stuck group or filter, even for an older server's flagged task", () => {
    const groups = groupTasks(
      [task("working"), task("stalled", { stuck: true }), task("waiting", { started: false })],
      "state",
    );
    expect(groups.active.map((group) => [group.title, group.tasks.map((t) => t.id)])).toEqual([
      ["In progress", ["working", "stalled"]],
      ["Not started", ["waiting"]],
    ]);
    const options = filterOptions([task("stalled", { stuck: true })], { doneOpen: false });
    expect(options.state.map((option) => option.label)).toEqual(["In progress"]);
  });

  describe("recovery asks", () => {
    const restart: RecoveryAsk = {
      id: "r-1",
      question: "It hasn't picked up new work in 5h. Restart it?",
      options: [
        { id: "restart_agent", label: "Restart" },
        { id: "leave", label: "Leave it" },
      ],
      ticket_ids: ["a", { project_id: "p-b", ticket_id: "b" }],
      raised_at: 10,
      cause: { kind: "receiver_down", agent: "Builder" },
    };

    it("lists each stalled task as its own Needs you row, through its ask", () => {
      const tasks = [
        task("a"),
        task("b", { project_id: "p-b" }),
        // Same ticket id on another board isn't covered by a board-qualified entry.
        task("b", { project_id: "p-c" }),
        task("c", { ask: { reason: "question", question: "Which?", recovery_id: "r-1" } }),
        task("asked", { needs_you: true }),
      ];
      const groups = groupTasks(tasks, "state", [restart]);
      const key = (t: GlobalTask) => `${t.project_id}/${t.id}`;
      expect(groups.needsYou.map(key)).toEqual(["p-a/a", "p-b/b", "p-a/c", "p-a/asked"]);
      expect([...groups.recoveries.values()]).toEqual([restart, restart, restart]);
      expect(groups.active.flatMap((g) => g.tasks.map(key))).toEqual(["p-c/b"]);
      expect(needsYouItemCount(tasks, [restart])).toBe(4);
    });

    it("answers a task through the ask it names, before an older one that lists it", () => {
      const newer: RecoveryAsk = { ...restart, id: "r-2", raised_at: 20, ticket_ids: [] };
      const tasks = [task("a", { ask: { reason: "question", question: "?", recovery_id: "r-2" } })];
      expect(groupTasks(tasks, "state", [restart, newer]).recoveries.get("p-a\u0000a")).toBe(newer);
    });

    it("sorts a stalled task among the questions by priority", () => {
      const tasks = [
        task("low", { needs_you: true, priority: "low" }),
        task("a", { priority: "urgent" }),
      ];
      expect(groupTasks(tasks, "state", [restart]).needsYou.map((t) => t.id)).toEqual(["a", "low"]);
    });

    it("leaves a done task out of its ask", () => {
      const groups = groupTasks([task("a", { state: "done" }), task("z")], "state", [restart]);
      expect(groups.recoveries.size).toBe(0);
      expect(groups.needsYou).toEqual([]);
      expect(needsYouItemCount([task("z")], [restart])).toBe(0);
    });
  });

  it("files a newer server's needs_you state under In progress in the State filter", () => {
    const options = filterOptions([task("a", { state: "needs_you" }), task("b")], {
      doneOpen: false,
    }).state;
    expect(options).toEqual([{ value: "in_progress", label: "In progress", count: 2 }]);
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

  it("filters by category, ignoring case, and by a ticket label", () => {
    const tasks = [
      task("a", {
        category: "Incidents",
        labels: [
          { key: "category", value: "Incidents" },
          { key: "area", value: "billing" },
        ],
      }),
      task("b", { category: "incidents", labels: [{ key: "assignee", value: "x" }] }),
      task("c", { category: "Releases", labels: [{ key: "area", value: "billing" }] }),
      task("d"),
    ];
    const options = filterOptions(tasks, { doneOpen: false });
    expect(options.category).toEqual([
      { value: "incidents", label: "Incidents", count: 2 },
      { value: "releases", label: "Releases", count: 1 },
      { value: NO_CATEGORY, label: "No category", count: 1 },
    ]);
    // The category and assignee labels have their own facets, so Label offers only the rest.
    expect(options.label.map((option) => option.value)).toEqual(["area=billing"]);
    expect(options.label[0].count).toBe(2);
    const incidents = applyTaskFilters(tasks, { ...EMPTY_TASK_FILTERS, category: ["incidents"] });
    expect(incidents.map((t) => t.id)).toEqual(["a", "b"]);
    const billingIncidents = applyTaskFilters(tasks, {
      ...EMPTY_TASK_FILTERS,
      category: ["incidents"],
      label: ["area=billing"],
    });
    expect(billingIncidents.map((t) => t.id)).toEqual(["a"]);
    const uncategorized = applyTaskFilters(tasks, {
      ...EMPTY_TASK_FILTERS,
      category: [NO_CATEGORY],
    });
    expect(uncategorized.map((t) => t.id)).toEqual(["d"]);
  });

  it("flags only unfinished tasks whose target date has passed", () => {
    const today = "2027-01-10";
    expect(isOverdue(task("a", { target_date: "2027-01-09" }), today)).toBe(true);
    expect(isOverdue(task("b", { target_date: "2027-01-10" }), today)).toBe(false);
    expect(isOverdue(task("c"), today)).toBe(false);
    expect(isOverdue(task("d", { target_date: "2027-01-01", state: "done" }), today)).toBe(false);
  });
});
