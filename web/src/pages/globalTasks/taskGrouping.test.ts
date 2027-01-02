import { describe, expect, it } from "vitest";

import type { GlobalTask, RecoveryAsk } from "@/lib/globalTasksApi";
import {
  applyTaskFilters,
  EMPTY_TASK_FILTERS,
  FILTER_KEYS,
  filterOptions,
  groupTasks,
  isOverdue,
  NO_CATEGORY,
  NO_PROJECT,
  needsYouItemCount,
  TASK_SORT_OPTIONS,
  tasksHeldUp,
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

  it("lists first the questions whose answers hold up the most tasks", () => {
    const waiting = (id: string) => ({
      project_id: "p-a",
      ticket_id: id,
      number: null,
      title: id,
      ask: null,
      needs_human: null,
    });
    const tasks = [
      task("urgent-alone", { needs_you: true, priority: "urgent" }),
      task("parent", {
        needs_you: true,
        priority: "low",
        ask_needs_you: true,
        waiting_on_all: [waiting("s1"), waiting("s2")],
      }),
      // Sub-tasks still working don't wait on the viewer's answer.
      task("busy-subtasks", {
        needs_you: true,
        priority: "high",
        progress: { done: 0, total: 5, state: "in_progress" },
      }),
      task("old-alone", { needs_you: true, priority: "urgent", created_at: 1 }),
    ];
    expect(groupTasks(tasks, "state").needsYou.map((t) => t.id)).toEqual([
      "parent",
      "old-alone",
      "urgent-alone",
      "busy-subtasks",
    ]);
  });

  it("orders by target date, nearest first, undated last, under the Target date sort", () => {
    const groups = groupTasks(
      [
        task("late", { target_date: "2027-02-01" }),
        task("none-old", { created_at: 1 }),
        task("soon", { target_date: "2027-01-01" }),
        task("none-new", { created_at: 50 }),
      ],
      "project",
      [],
      "target",
    );
    expect(groups.active[0].tasks.map((t) => t.id)).toEqual([
      "soon",
      "late",
      "none-old",
      "none-new",
    ]);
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
    expect(order(groupTasks(mixed(), "project", [], "default"))).toEqual(
      order(groupTasks(mixed(), "project")),
    );
    expect(order(groupTasks(mixed(), "project", [], "priority"))).toEqual(
      order(groupTasks(mixed(), "project")),
    );
  });

  it.each([
    ["updated", ["low-new", "none-recent", "high-recent", "medium-soon", "urgent", "high-old"]],
    ["created", ["medium-soon", "high-recent", "low-new", "high-old", "urgent", "none-recent"]],
    ["target", ["medium-soon", "high-recent", "urgent", "high-old", "low-new", "none-recent"]],
  ] as const)("sorts by %s", (sort, expected) => {
    expect(order(groupTasks(mixed(), "project", [], sort))).toEqual(expected);
  });

  it("keeps Needs you on top whatever the sort", () => {
    const tasks = [
      task("plain", { priority: "urgent", updated_at: 900, created_at: 900 }),
      task("asked", { needs_you: true, updated_at: 1, created_at: 1 }),
    ];
    for (const option of TASK_SORT_OPTIONS) {
      const groups = groupTasks(tasks, "state", [], option.value);
      expect(groups.needsYou.map((t) => t.id)).toEqual(["asked"]);
      expect(order(groups)).toEqual(["plain"]);
    }
  });

  it("lists Done most recently finished first, whatever the sort", () => {
    const done = { state: "done" as const };
    const tasks = [
      task("done-first", { ...done, priority: "urgent", updated_at: 100, created_at: 300 }),
      task("done-last", { ...done, updated_at: 300, created_at: 100 }),
      task("done-middle", { ...done, priority: "high", updated_at: 200, created_at: 200 }),
    ];
    for (const option of TASK_SORT_OPTIONS) {
      expect(groupTasks(tasks, "state", [], option.value).done.map((t) => t.id)).toEqual([
        "done-last",
        "done-middle",
        "done-first",
      ]);
    }
  });

  it("counts a handed-off task as to-do until its worker starts", () => {
    const handOff = { agent: "Builder", session_id: null, since: 0, stalled: false };
    const tasks = [
      task("unpicked", { hand_off: { ...handOff, started: false } }),
      task("picked", { hand_off: { ...handOff, started: true } }),
      task("acked", { hand_off: { ...handOff, started: false, their_task: "T-3" } }),
      // The server can't tell: the task's own stage decides.
      task("unknown", { started: false, hand_off: { ...handOff, started: null } }),
    ];
    for (const groupBy of ["state", "project", "agent"] as const) {
      const groups = groupTasks(tasks, groupBy);
      const toDo = groups.active.filter((g) => g.state === "to-do");
      expect(toDo.flatMap((g) => g.tasks.map((t) => t.id))).toEqual(
        groupBy === "state" ? ["unpicked", "unknown"] : [],
      );
    }
    expect(groupTasks(tasks, "state").active.map((g) => g.title)).toEqual(["In progress", "To do"]);
    // Grouped by project or agent, groups stay as they are; the row's icon tells to-do apart.
    expect(groupTasks(tasks, "project").active.map((g) => g.state)).toEqual(["in-progress"]);
    expect(groupTasks(tasks, "state").active.map((g) => g.kind)).toEqual(["state", "state"]);
    expect(groupTasks(tasks, "project").active.map((g) => g.kind)).toEqual(["project"]);
    expect(groupTasks(tasks, "agent").active.map((g) => g.kind)).toEqual(["agent"]);
  });

  it("has no Stuck group or filter, even for an older server's flagged task", () => {
    const groups = groupTasks(
      [task("working"), task("stalled", { stuck: true }), task("waiting", { started: false })],
      "state",
    );
    expect(groups.active.map((group) => [group.title, group.tasks.map((t) => t.id)])).toEqual([
      ["In progress", ["working", "stalled"]],
      ["To do", ["waiting"]],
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

    it("puts a stall holding up several listed tasks before a question about one", () => {
      const tasks = [
        task("urgent", { needs_you: true, priority: "urgent" }),
        task("a", { priority: "low" }),
        task("b", { project_id: "p-b", priority: "low" }),
      ];
      expect(groupTasks(tasks, "state", [restart]).needsYou.map((t) => t.id)).toEqual([
        "a",
        "b",
        "urgent",
      ]);
      // A covered task that's done or not listed holds nothing up.
      const alone = [tasks[0], tasks[1], task("b", { project_id: "p-b", state: "done" })];
      expect(groupTasks(alone, "state", [restart]).needsYou.map((t) => t.id)).toEqual([
        "urgent",
        "a",
      ]);
    });

    it("asks about an agent's not-started tasks once, on the oldest, and keeps the rest listed", () => {
      const notStarted: RecoveryAsk = {
        id: "not_started:p-a",
        question: "Scout isn't running, so 3 tasks can't start.",
        options: [
          { id: "start", label: "Start it now" },
          { id: "cancel", label: "Cancel 3 tasks" },
        ],
        ticket_ids: ["newest", "oldest", "middle"],
        raised_at: 10,
        cause: { kind: "not_started", agent: "Scout" },
      };
      const tasks = [
        task("newest", { started: false, created_at: 30 }),
        task("oldest", { started: false, created_at: 10 }),
        task("middle", { started: false, created_at: 20 }),
      ];
      const groups = groupTasks(tasks, "state", [notStarted]);
      expect(groups.needsYou.map((t) => t.id)).toEqual(["oldest"]);
      expect([...groups.recoveries.keys()]).toEqual(["p-a\u0000oldest"]);
      expect(groups.active.flatMap((g) => g.tasks.map((t) => t.id)).sort()).toEqual([
        "middle",
        "newest",
      ]);
      expect(needsYouItemCount(tasks, [notStarted])).toBe(1);
      // It holds up every task it covers, so it sorts ahead of a question about one.
      const withQuestion = [...tasks, task("asked", { needs_you: true, priority: "urgent" })];
      expect(groupTasks(withQuestion, "state", [notStarted]).needsYou.map((t) => t.id)).toEqual([
        "oldest",
        "asked",
      ]);
    });

    it("asks about an agent's still-down tasks once, on the oldest, with their count", () => {
      const stillDown: RecoveryAsk = {
        id: "still_down:p-a",
        question: "Scout couldn't keep its work running, so 2 tasks stopped.",
        options: [
          { id: "retry", label: "Try again" },
          { id: "cancel", label: "Cancel 2 tasks" },
        ],
        ticket_ids: ["newer", "older"],
        raised_at: 10,
        cause: { kind: "still_down", agent: "Scout" },
      };
      const tasks = [
        task("newer", { stuck: true, created_at: 20 }),
        task("older", { stuck: true, created_at: 10 }),
      ];
      const groups = groupTasks(tasks, "state", [stillDown]);
      expect(groups.needsYou.map((t) => t.id)).toEqual(["older"]);
      expect(tasksHeldUp(groups.needsYou[0], groups)).toBe(2);
      expect(needsYouItemCount(tasks, [stillDown])).toBe(1);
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

  it("lists tasks nobody has picked up under To do, and filters them apart", () => {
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
      ["To do", ["waiting"]],
    ]);
    expect(groups.active.map((g) => g.state)).toEqual(["in-progress", "to-do"]);
    const options = filterOptions(tasks, { doneOpen: false }).state;
    expect(options.map((option) => [option.label, option.count])).toEqual([
      ["Canceled", 1],
      ["Done", 1],
      ["In progress", 2],
      ["To do", 1],
    ]);
    // Done leaves canceled tasks out, as the Done heading's count does.
    const done = options.find((option) => option.label === "Done")!.value;
    const finished = applyTaskFilters(tasks, { ...EMPTY_TASK_FILTERS, state: [done] });
    expect(finished.map((t) => t.id)).toEqual(["finished"]);
    const notStarted = options.find((option) => option.label === "To do")!.value;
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

  it("lists categories by count, most first, with No category last however many", () => {
    const tasks = [
      task("a", { category: "Agent setup" }),
      task("u1", { category: "UI fixes" }),
      task("u2", { category: "UI fixes" }),
      task("q1", { category: "Questions" }),
      task("q2", { category: "Questions" }),
      task("n1"),
      task("n2"),
      task("n3"),
    ];
    expect(filterOptions(tasks, { doneOpen: false }).category.map((o) => o.label)).toEqual([
      "Questions",
      "UI fixes",
      "Agent setup",
      "No category",
    ]);
    // Category and Label lead the Filter menu.
    expect(FILTER_KEYS.slice(0, 2)).toEqual(["category", "label"]);
  });

  it("flags only unfinished tasks whose target date has passed", () => {
    const today = "2027-01-10";
    expect(isOverdue(task("a", { target_date: "2027-01-09" }), today)).toBe(true);
    expect(isOverdue(task("b", { target_date: "2027-01-10" }), today)).toBe(false);
    expect(isOverdue(task("c"), today)).toBe(false);
    expect(isOverdue(task("d", { target_date: "2027-01-01", state: "done" }), today)).toBe(false);
  });
});

describe("the Source filter", () => {
  const sourceOf = (kind: string, name: string, who: string | null = null) => ({
    kind,
    name,
    where: null,
    who,
    when: null,
    url: null,
    quote: null,
    automation: null,
  });

  it("offers each structured source kind and filters by it", () => {
    const pd = task("pd", { source: sourceOf("pagerduty", "PagerDuty") });
    const slack = task("slack", { source: sourceOf("slack", "Slack") });
    const none = task("none");
    const tasks = [pd, slack, none];
    const options = filterOptions(tasks, { doneOpen: false }).source;
    expect(options).toEqual([
      { value: "pagerduty", label: "PagerDuty", count: 1 },
      { value: "slack", label: "Slack", count: 1 },
    ]);
    expect(
      applyTaskFilters(tasks, { ...EMPTY_TASK_FILTERS, source: ["pagerduty"] }).map((t) => t.id),
    ).toEqual(["pd"]);
  });

  it("labels the person kind People, whether the request is the viewer's or another's", () => {
    const own = task("own", { source: sourceOf("person", "You", "a@example.com") });
    const copied = task("copied", { source: sourceOf("person", "Someone") });
    const options = filterOptions([own, copied], { doneOpen: false }).source;
    expect(options).toEqual([{ value: "person", label: "People", count: 2 }]);
  });

  it("filters to one goal by its id, whether the server sends the id or the goal", () => {
    const tasks = [
      task("byId", { goal_id: "g-1", goal: { id: "g-1", title: "Launch" } }),
      task("byObject", { goal: { id: "g-1", title: "Launch" } }),
      task("other", { goal_id: "g-2", goal: { id: "g-2", title: "Hiring" } }),
      task("none"),
    ];
    const filtered = applyTaskFilters(tasks, { ...EMPTY_TASK_FILTERS, goal: "g-1" });
    expect(filtered.map((t) => t.id)).toEqual(["byId", "byObject"]);
    expect(applyTaskFilters(tasks, EMPTY_TASK_FILTERS)).toHaveLength(4);
  });

  it("offers each goal once, by title, counting the rows it lists", () => {
    const tasks = [
      task("a", { goal_id: "g-2", goal: { id: "g-2", title: "Hiring" } }),
      task("b", { goal_id: "g-1", goal: { id: "g-1", title: "Launch" } }),
      task("c", { goal_id: "g-1", goal: { id: "g-1", title: "Launch" } }),
      task("d"),
    ];
    expect(filterOptions(tasks, { doneOpen: false }).goal).toEqual([
      { value: "g-2", label: "Hiring", count: 1 },
      { value: "g-1", label: "Launch", count: 2 },
    ]);
  });

  it("reads a typed lifecycle over the legacy state", () => {
    const tasks = [
      task("waiting", { lifecycle_state: "waiting_on_user" }),
      task("stuck", { lifecycle_state: "stuck" }),
      task("running", { lifecycle_state: "running" }),
      task("canceled", {
        lifecycle_state: "canceled",
        state: "in_progress",
        stage: { id: "done", name: "Done", is_complete: true, outcome: "cancelled" },
      }),
      task("finished", { lifecycle_state: "done", state: "done" }),
    ];
    const groups = groupTasks(tasks, "state");
    expect(groups.needsYou.map((t) => t.id).sort()).toEqual(["stuck", "waiting"]);
    expect(groups.active.flatMap((g) => g.tasks).map((t) => t.id)).toEqual(["running"]);
    expect(groups.done.map((t) => t.id).sort()).toEqual(["canceled", "finished"]);

    const states = filterOptions(tasks, { doneOpen: true }).state.map((o) => o.label);
    expect(states).toContain("Canceled");
    expect(states).toContain("Done");
    expect(isOverdue(task("late", { lifecycle_state: "done", target_date: "2000-01-01" }))).toBe(
      false,
    );
  });

  it("keeps legacy grouping when a server sends no lifecycle", () => {
    const tasks = [task("open"), task("finished", { state: "done" })];
    const groups = groupTasks(tasks, "state");
    expect(groups.active.flatMap((g) => g.tasks).map((t) => t.id)).toEqual(["open"]);
    expect(groups.done.map((t) => t.id)).toEqual(["finished"]);
  });

  it("groups queued lifecycle tasks under To do rather than In progress, matching detail status", () => {
    const queuedOmittedStarted = task("queued-omitted", {
      lifecycle_state: "queued",
      stage: { id: "queued", name: "Queued", is_complete: false, outcome: null },
    });
    const queuedExplicit = task("queued-explicit", {
      lifecycle_state: "queued",
      started: false,
      stage: { id: "queued", name: "Queued", is_complete: false, outcome: null },
    });
    const queuedStaleStarted = task("queued-stale-started", {
      lifecycle_state: "queued",
      started: true,
      stage: { id: "queued", name: "Queued", is_complete: false, outcome: null },
    });
    const running = task("running", {
      lifecycle_state: "running",
      started: true,
      stage: { id: "running", name: "In progress", is_complete: false, outcome: null },
    });
    const groups = groupTasks(
      [queuedOmittedStarted, queuedExplicit, queuedStaleStarted, running],
      "state",
    );
    const inProgress = groups.active.find((g) => g.state === "in-progress");
    const toDo = groups.active.find((g) => g.state === "to-do");
    expect(inProgress?.tasks.map((t) => t.id)).toEqual(["running"]);
    expect(toDo?.tasks.map((t) => t.id).sort()).toEqual([
      "queued-explicit",
      "queued-omitted",
      "queued-stale-started",
    ]);
  });
});
