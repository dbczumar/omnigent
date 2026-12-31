import { describe, expect, it } from "vitest";
import type { GlobalTask } from "@/lib/globalTasksApi";
import type { Bubble } from "@/lib/renderItems";
import type { ScheduledTask, ScheduledTaskRun } from "@/lib/scheduledTasksApi";
import {
  emptyTriggerFields,
  encodeTriggerPrompt,
  type TriggerSource,
} from "@/components/scheduled/triggerTemplates";
import {
  agentBoardOfSession,
  checkedAgeLabel,
  isTicketWorkerOf,
  isWatchAutomation,
  isAutomationRunning,
  isWorkingSession,
  JUST_FILED_MS,
  runningTasksOf,
  runningWorkStartedAt,
  scheduledWatchSource,
  startedAgoLabel,
  tasksFiledByWatches,
  watchesOfAgent,
  watchAccessibleName,
  watchCheckedAt,
  watchSourceLabel,
  watchSourceOf,
  oldestStampedBlockS,
  watchFiledTasksOf,
  withFiledTaskBubbles,
  workerSessionIds,
  workerSessionsOf,
  workersToStop,
} from "./agentActivity";

const NOW_MS = Date.UTC(2026, 11, 30, 12, 0, 0);
const NOW_S = NOW_MS / 1000;

const GMAIL = "This automation watches Gmail and starts one Omnigent session for each new email.";

function task(overrides: Partial<ScheduledTask>): ScheduledTask {
  return {
    id: "t",
    name: "t",
    prompt: "Do the thing.",
    sessionMode: "new",
    ...overrides,
  } as ScheduledTask;
}

function row(overrides: Partial<GlobalTask> & { id: string }): GlobalTask {
  return { title: overrides.id, state: "in_progress", ...overrides } as GlobalTask;
}

describe("checkedAgeLabel", () => {
  it("shows the short age of the last check", () => {
    expect(checkedAgeLabel(NOW_S - 120, NOW_MS)).toBe("2m");
    expect(checkedAgeLabel(NOW_S - 3 * 3600, NOW_MS)).toBe("3h");
  });

  it("shows nothing before the first check", () => {
    expect(checkedAgeLabel(null, NOW_MS)).toBeNull();
    expect(checkedAgeLabel(undefined, NOW_MS)).toBeNull();
  });
});

describe("startedAgoLabel", () => {
  it("reads a start time as a plain phrase", () => {
    expect(startedAgoLabel(NOW_MS - 30_000, NOW_MS)).toBe("just now");
    expect(startedAgoLabel(NOW_MS - 12 * 60_000, NOW_MS)).toBe("12 min ago");
    expect(startedAgoLabel(NOW_MS - 3 * 3_600_000, NOW_MS)).toBe("3 h ago");
    expect(startedAgoLabel(NOW_MS - 2 * 86_400_000, NOW_MS)).toBe("2 d ago");
  });
});

describe("watches", () => {
  it("counts an automation from a trigger template that continues one session", () => {
    expect(isWatchAutomation(task({ prompt: GMAIL, sessionMode: "continue" }))).toBe(true);
    expect(isWatchAutomation(task({ prompt: GMAIL, sessionMode: "new" }))).toBe(false);
    expect(isWatchAutomation(task({ prompt: "Plain prompt.", sessionMode: "continue" }))).toBe(
      false,
    );
  });

  it("keeps only the watches aimed at the agent's board", () => {
    const mine = task({ id: "mine", prompt: GMAIL, sessionMode: "continue", omniAgentId: "b" });
    const other = task({ id: "other", prompt: GMAIL, sessionMode: "continue", omniAgentId: "x" });
    expect(watchesOfAgent("b", [mine, other]).map((t) => t.id)).toEqual(["mine"]);
  });

  it("finds the source template a watch reads", () => {
    expect(watchSourceOf(task({ prompt: GMAIL }))?.source).toBe("gmail");
    expect(watchSourceOf(task({ prompt: "Plain prompt." }))).toBeNull();
  });
});

describe("scheduled watches", () => {
  const WEEKDAYS = "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9,13,17;BYMINUTE=0";
  const slack = task({
    id: "slack",
    name: "Weekday Slack watch: what needs me",
    prompt: "Check my messages for work I need to do.",
    rrule: WEEKDAYS,
    nextRunAt: "2026-12-31T17:00:00Z",
    omniAgentId: "b",
  });
  const scheduled = (overrides: Partial<ScheduledTask>) =>
    task({ rrule: WEEKDAYS, nextRunAt: "2026-12-31T17:00:00Z", ...overrides });

  it("counts a recurring automation that names a source as watching it", () => {
    expect(scheduledWatchSource(slack)).toBe("slack");
    expect(scheduledWatchSource(scheduled({ prompt: "Look through my gmail inbox." }))).toBe(
      "gmail",
    );
    expect(
      scheduledWatchSource(scheduled({ prompt: "Check new invites on Google  Calendar." })),
    ).toBe("google_calendar");
    expect(scheduledWatchSource(scheduled({ prompt: "Monitor my linear tickets." }))).toBe(
      "linear",
    );
    expect(watchSourceOf(slack)?.source).toBe("slack");
  });

  it("takes the source the name names before the prompt's, and the first one named", () => {
    const both = scheduled({ name: "Check Jira and Slack", prompt: "Check Gmail." });
    expect(scheduledWatchSource(both)).toBe("jira");
    expect(scheduledWatchSource(scheduled({ name: "Daily", prompt: "Check Gmail." }))).toBe(
      "gmail",
    );
  });

  it("leaves out one-time runs, unscheduled automations and ones that name no source", () => {
    expect(scheduledWatchSource({ ...slack, rrule: "FREQ=DAILY;COUNT=1" })).toBeNull();
    expect(scheduledWatchSource({ ...slack, rrule: null })).toBeNull();
    expect(
      scheduledWatchSource(task({ prompt: "Summarize the week.", rrule: WEEKDAYS })),
    ).toBeNull();
    // "linear" as an everyday word is not the service.
    expect(
      scheduledWatchSource(task({ prompt: "Fit a linear model to sales.", rrule: WEEKDAYS })),
    ).toBeNull();
  });

  it("keeps the scheduled watches filed on the agent's board", () => {
    const filed = task({ ...slack, id: "filed", omniAgentId: null, projectId: "b" });
    const other = task({ ...slack, id: "other", omniAgentId: "x", projectId: "x" });
    // Another agent's automation filed on this board is that agent's watch.
    const onBoard = task({ ...slack, id: "on-board", omniAgentId: "x", projectId: "b" });
    expect(watchesOfAgent("b", [slack, filed, other, onBoard]).map((t) => t.id)).toEqual([
      "slack",
      "filed",
    ]);
  });

  it("checks its source each time it runs", () => {
    const ran = { ...slack, lastRunAt: NOW_S - 60, lastCheckedAt: null };
    expect(watchCheckedAt(ran)).toBe(NOW_S - 60);
    expect(isAutomationRunning({ ...ran, lastRunStatus: "running" })).toBe(true);
    expect(isAutomationRunning({ ...ran, lastRunStatus: "succeeded" })).toBe(false);
    // A trigger reports its own checks, which its runs don't stand for.
    const trigger = task({ prompt: GMAIL, sessionMode: "continue", lastRunAt: NOW_S - 60 });
    expect(watchCheckedAt(trigger)).toBeNull();
    expect(isAutomationRunning({ ...trigger, lastRunStatus: "running" })).toBe(false);
  });
});

describe("agentBoardOfSession", () => {
  it("is the agent's board for an agent's thread", () => {
    expect(
      agentBoardOfSession({ projectId: "board-1", labels: { omni_agent_thread: "agent-1" } }),
    ).toBe("board-1");
    expect(agentBoardOfSession({ projectId: null, labels: { omni_agent_thread: "agent-1" } })).toBe(
      "agent-1",
    );
  });

  it("is null for a chat that isn't an agent's thread, so it shows no tray", () => {
    expect(agentBoardOfSession({ projectId: "board-1", labels: {} })).toBeNull();
    expect(agentBoardOfSession({ projectId: "board-1", labels: null })).toBeNull();
    expect(agentBoardOfSession(undefined)).toBeNull();
  });
});

describe("running tasks", () => {
  it("counts a task whose own session runs", () => {
    expect(runningTasksOf([row({ id: "a", spinning: true })]).map((t) => t.id)).toEqual(["a"]);
  });

  it("counts a parent the server marks as spinning, through its sub-task", () => {
    const parent = row({
      id: "parent",
      spinning: true,
      sub_tasks: [row({ id: "sub", spinning: true })],
    });
    expect(runningTasksOf([parent]).map((t) => t.id)).toEqual(["parent"]);
  });

  it("takes the server's flag alone, so a parent it doesn't mark spinning is not counted", () => {
    const parent = row({
      id: "parent",
      spinning: false,
      sub_tasks: [row({ id: "sub", spinning: true })],
    });
    expect(runningTasksOf([parent])).toEqual([]);
  });

  it("ignores a done task, and a sub-task that is done though flagged running", () => {
    const finished = row({ id: "done", state: "done", spinning: true });
    const parent = row({
      id: "parent",
      sub_tasks: [row({ id: "sub", spinning: true, state: "done" })],
    });
    expect(runningTasksOf([finished, parent])).toEqual([]);
  });
});

describe("worker sessions", () => {
  it("lists the parent's workers and a running sub-task's, each with the task it's listed under", () => {
    const parent = row({
      id: "parent",
      worker_session_ids: ["p1"],
      sub_tasks: [
        row({ id: "idle-sub", worker_session_ids: ["i1"] }),
        row({ id: "run-sub", running: true, spinning: true, worker_session_ids: ["s1", "p1"] }),
      ],
    });
    const refs = workerSessionsOf(parent);
    expect(refs).toEqual([
      { sessionId: "p1", ticketId: "parent", listedRunning: false },
      { sessionId: "s1", ticketId: "run-sub", listedRunning: true },
      { sessionId: "p1", ticketId: "run-sub", listedRunning: true },
    ]);
    expect(workerSessionIds(refs)).toEqual(["p1", "s1"]);
  });

  it("accepts a session only when the server labels it as that task's worker", () => {
    const labels = { "omnigent.factory_ticket_worker": "t-1" };
    expect(isTicketWorkerOf({ labels }, "t-1")).toBe(true);
    expect(isTicketWorkerOf({ labels }, "t-2")).toBe(false);
    expect(isTicketWorkerOf({ labels: {} }, "t-1")).toBe(false);
    expect(isTicketWorkerOf({ labels: null }, "t-1")).toBe(false);
  });
});

describe("working sessions", () => {
  interface Read {
    status: string;
    backgroundWorkRunning?: boolean;
    archived?: boolean;
    createdAt: number;
    labels: Record<string, string>;
  }
  const session = (
    status: string,
    options: { bg?: boolean; ticket?: string; ageS?: number; archived?: boolean } = {},
  ): Read => ({
    status,
    backgroundWorkRunning: options.bg,
    archived: options.archived,
    createdAt: NOW_S - (options.ageS ?? 0),
    labels: { "omnigent.factory_ticket_worker": options.ticket ?? "sub" },
  });
  const ref = (sessionId: string, ticketId = "sub", listedRunning = true) => ({
    sessionId,
    ticketId,
    listedRunning,
  });
  const reads = (entries: Record<string, Read | undefined>) => new Map(Object.entries(entries));

  it("counts a turn, a wait on agents, and background work after an idle turn", () => {
    expect(isWorkingSession(session("running"))).toBe(true);
    expect(isWorkingSession(session("waiting"))).toBe(true);
    expect(isWorkingSession(session("idle", { bg: true }))).toBe(true);
    expect(isWorkingSession(session("idle", { bg: false }))).toBe(false);
    expect(isWorkingSession(session("idle"))).toBe(false);
    expect(isWorkingSession(session("failed"))).toBe(false);
  });

  it("a sub-task that spins with no live worker has no workers to stop or to time", () => {
    const parent = row({
      id: "parent",
      spinning: true,
      sub_tasks: [row({ id: "sub", spinning: true, running: false, worker_session_ids: ["sw1"] })],
    });
    const refs = workerSessionsOf(parent);
    const sessions = reads({ sw1: session("idle", { bg: true, ageS: 600 }) });
    expect(refs.some((item) => item.listedRunning)).toBe(false);
    expect(workersToStop(refs, sessions)).toEqual([]);
    expect(runningWorkStartedAt(refs, sessions)).toBeNull();
  });

  it("takes a running sub-task's idle-status worker with background work as its running work", () => {
    const refs = [ref("bg"), ref("idle"), ref("parent", "parent", false)];
    const sessions = reads({
      bg: session("idle", { bg: true, ageS: 600 }),
      idle: session("idle", { ageS: 3600 }),
      parent: session("idle", { ticket: "parent", ageS: 7200 }),
    });
    expect(runningWorkStartedAt(refs, sessions)).toBe((NOW_S - 600) * 1000);
    expect(workersToStop(refs, sessions)).toEqual(["bg"]);
  });

  it("takes only the newest labelled worker when none of a running task's sessions works", () => {
    // The list reports the sub-task running, but its sessions' snapshots all read idle. w-old
    // was replaced by w-new; the chat isn't a worker.
    const refs = [ref("chat"), ref("w-new"), ref("w-old"), ref("parent", "parent", false)];
    const sessions = reads({
      chat: session("idle", { ticket: "other-task", ageS: 60 }),
      "w-new": session("idle", { ageS: 300 }),
      "w-old": session("idle", { ageS: 3600 }),
      parent: session("idle", { ticket: "parent", ageS: 7200 }),
    });
    expect(runningWorkStartedAt(refs, sessions)).toBe((NOW_S - 300) * 1000);
    expect(workersToStop(refs, sessions)).toEqual(["w-new"]);
  });

  it("skips archived sessions, as working ones and as the newest worker", () => {
    const refs = [ref("archived-bg"), ref("archived-new"), ref("w")];
    const sessions = reads({
      "archived-bg": session("idle", { bg: true, archived: true, ageS: 60 }),
      "archived-new": session("idle", { archived: true, ageS: 120 }),
      w: session("idle", { ageS: 900 }),
    });
    expect(runningWorkStartedAt(refs, sessions)).toBe((NOW_S - 900) * 1000);
    expect(workersToStop(refs, sessions)).toEqual(["w"]);
  });

  it("waits for every session of a running task before taking its newest worker", () => {
    const refs = [ref("w1"), ref("w2")];
    const sessions = reads({ w1: session("idle"), w2: undefined });
    expect(runningWorkStartedAt(refs, sessions)).toBeNull();
    expect(workersToStop(refs, sessions)).toEqual([]);
  });

  it("stops only labelled workers, and a working chat leaves the idle worker alone", () => {
    const refs = [ref("chat"), ref("w1")];
    const sessions = reads({
      chat: session("running", { ticket: "other-task" }),
      w1: session("idle"),
    });
    expect(workersToStop(refs, sessions)).toEqual([]);
  });

  it("never stops a working coordinator of a task the list doesn't report running", () => {
    const refs = [ref("coordinator", "parent", false), ref("w", "sub")];
    const sessions = reads({
      coordinator: session("waiting", { ticket: "parent", ageS: 7200 }),
      w: session("idle", { bg: true, ageS: 60 }),
    });
    expect(runningWorkStartedAt(refs, sessions)).toBe((NOW_S - 60) * 1000);
    expect(workersToStop(refs, sessions)).toEqual(["w"]);
  });

  it("counts a working chat under every running task it's listed under", () => {
    // The chat runs, unlabelled, under both the running parent and the running sub-task, so
    // neither task falls back to taking the sub-task's idle worker.
    const refs = [ref("chat", "parent"), ref("chat", "sub"), ref("w", "sub")];
    const sessions = reads({
      chat: session("running", { ticket: "other-task", ageS: 60 }),
      w: session("idle", { ageS: 600 }),
    });
    expect(workersToStop(refs, sessions)).toEqual([]);
    expect(runningWorkStartedAt(refs, sessions)).toBe((NOW_S - 60) * 1000);
  });

  it("takes the newest worker in the sub-task's own link order", () => {
    // w-old is also linked to the parent, which lists it first.
    const refs = [ref("w-old", "parent", false), ref("w-new", "sub"), ref("w-old", "sub")];
    const sessions = reads({
      "w-old": session("idle", { ageS: 3600 }),
      "w-new": session("idle", { ageS: 300 }),
    });
    expect(workersToStop(refs, sessions)).toEqual(["w-new"]);
    expect(runningWorkStartedAt(refs, sessions)).toBe((NOW_S - 300) * 1000);
  });

  it("takes no idle worker when the fallback is off", () => {
    const refs = [ref("w"), ref("bg")];
    const sessions = reads({ w: session("idle"), bg: session("idle", { bg: true }) });
    expect(workersToStop(refs, sessions, { fallback: false })).toEqual(["bg"]);
    expect(workersToStop([ref("w")], reads({ w: session("idle") }), { fallback: false })).toEqual(
      [],
    );
  });

  it("takes a session linked under both a task and its sub-task as its labelled one's", () => {
    // Listed under the parent first, labelled as the sub-task's worker.
    const refs = [ref("w", "parent", false), ref("w", "sub")];
    const sessions = reads({ w: session("idle", { bg: true, ageS: 600 }) });
    expect(runningWorkStartedAt(refs, sessions)).toBe((NOW_S - 600) * 1000);
    expect(workersToStop(refs, sessions)).toEqual(["w"]);
  });
});

describe("just-filed tasks", () => {
  const run = (id: string, agoS: number, added = false, projectId = "b") =>
    ({
      scheduledAt: NOW_S - agoS,
      agentTicket: { id, added, projectId, number: 1, title: id },
    }) as unknown as ScheduledTaskRun;

  it("counts a task filed within the last day, and not one filed earlier", () => {
    const filed = tasksFiledByWatches(
      [[run("recent", 3600), run("old", JUST_FILED_MS / 1000 + 60)]],
      "b",
      NOW_MS,
    );
    expect([...filed]).toEqual(["recent"]);
  });

  it("does not count a run that only added to an open task, or one on another board", () => {
    const filed = tasksFiledByWatches(
      [[run("added", 60, true), run("elsewhere", 60, false, "other")]],
      "b",
      NOW_MS,
    );
    expect(filed.size).toBe(0);
  });
});

/** A watch prompt encoded the way the automation form saves it, with its trigger header. */
function triggerPrompt(
  source: TriggerSource,
  event: string,
  scope: string,
  extra: { scopeOperator?: "contains" } = {},
): string {
  return encodeTriggerPrompt(
    {
      ...emptyTriggerFields(source),
      source,
      event,
      scope,
      ...extra,
      instructions: "Summarize.",
      worker: { placement: "same_host", agentId: null, model: "", effort: "", permissionMode: "" },
    },
    { sessionLink: "/c/CONVERSATION_ID" },
  );
}

describe("watchSourceLabel", () => {
  it("names a Gmail watch by its service", () => {
    expect(watchSourceLabel(task({ name: "Inbound mail", prompt: GMAIL }))).toBe("Gmail");
  });

  it("names a PagerDuty watch by its service, not its automation name", () => {
    const prompt = triggerPrompt("pagerduty", "triggered", "Omnigent", {
      scopeOperator: "contains",
    });
    expect(
      watchSourceLabel(task({ name: "Omnigent PagerDuty on-call investigator", prompt })),
    ).toBe("PagerDuty");
  });

  it("names a Slack channel watch by the channel", () => {
    const prompt = triggerPrompt("slack", "posted", "#general");
    expect(watchSourceLabel(task({ name: "Team chatter", prompt }))).toBe("#general");
  });

  it("names a Slack watch with no named channel by the service", () => {
    const direct = triggerPrompt("slack", "dm", "@teammate");
    expect(watchSourceLabel(task({ name: "Direct messages", prompt: direct }))).toBe("Slack");
    const byId = triggerPrompt("slack", "posted", "C0123ABCD");
    expect(watchSourceLabel(task({ name: "By channel ID", prompt: byId }))).toBe("Slack");
  });

  it("falls back to the automation's name, cut short, for a prompt with no known source", () => {
    expect(
      watchSourceLabel(
        task({ name: "Watch the vendor invoices inbox for overdue payments", prompt: "Plain." }),
      ),
    ).toBe("Watch the vendor invoic…");
    expect(watchSourceLabel(task({ name: "Short", prompt: "Plain." }))).toBe("Short");
  });

  it("adds the count of the other named Slack channels, and skips channel IDs", () => {
    const prompt = triggerPrompt("slack", "posted", "#general, #random, C0123ABCD");
    expect(watchSourceLabel(task({ name: "Team chatter", prompt }))).toBe("#general +1");
  });

  it("caps a long Slack channel name with the same ellipsis as a fallback name", () => {
    const prompt = triggerPrompt("slack", "posted", "#release-notification-updates-archive");
    expect(watchSourceLabel(task({ name: "Release notes", prompt }))).toBe(
      "#release-notification-u…",
    );
    const several = triggerPrompt("slack", "posted", "#release-notification-updates, #random");
    const label = watchSourceLabel(task({ name: "Release notes", prompt: several }));
    expect(label).toBe("#release-notificatio… +1");
    expect(Array.from(label)).toHaveLength(24);
  });

  it("cuts a fallback name by code points, so an emoji is never split", () => {
    const name = "🚀".repeat(30);
    expect(watchSourceLabel(task({ name, prompt: "Plain." }))).toBe(`${"🚀".repeat(23)}…`);
  });
});

describe("watchAccessibleName", () => {
  it("says a running check is checking, whatever its last age", () => {
    expect(watchAccessibleName("Gmail emails", "4m", true)).toBe("Gmail emails, checking");
  });

  it("says a check that just finished was checked just now", () => {
    expect(watchAccessibleName("Gmail emails", "now", false)).toBe(
      "Gmail emails, checked just now",
    );
  });

  it("says how long ago a watch was checked", () => {
    expect(watchAccessibleName("Gmail emails", "4m", false)).toBe("Gmail emails, checked 4m ago");
  });

  it("leaves the bare name before the first check, and for an empty age", () => {
    expect(watchAccessibleName("Gmail emails", null, false)).toBe("Gmail emails");
    expect(watchAccessibleName("Gmail emails", "", false)).toBe("Gmail emails");
  });
});

describe("watchFiledTasksOf", () => {
  const watch = task({
    id: "w",
    name: "Inbound mail",
    omniAgentId: "b",
    sessionMode: "continue",
    prompt: GMAIL,
  });
  const filedRun = (id: string, agoS: number, overrides: Record<string, unknown> = {}) =>
    ({
      scheduledAt: NOW_S - agoS,
      agentTicket: { id, added: false, projectId: "b", number: 1, title: id, ...overrides },
    }) as unknown as ScheduledTaskRun;

  it("lists each task a watch filed, oldest first, with the watch's source", () => {
    const lines = watchFiledTasksOf([watch], [[filedRun("new", 60), filedRun("old", 3600)]]);
    expect(lines).toEqual([
      { ticketId: "old", projectId: "b", title: "old", source: "Gmail", filedAt: NOW_S - 3600 },
      { ticketId: "new", projectId: "b", title: "new", source: "Gmail", filedAt: NOW_S - 60 },
    ]);
  });

  it("skips a run that added to an open task, a deleted task, and a task on another board", () => {
    const lines = watchFiledTasksOf(
      [watch],
      [
        [
          filedRun("added", 60, { added: true }),
          filedRun("deleted", 60, { title: null }),
          filedRun("elsewhere", 60, { projectId: "other" }),
        ],
      ],
    );
    expect(lines).toEqual([]);
  });
});

describe("withFiledTaskBubbles", () => {
  const bubble = (kind: "user" | "assistant", createdAtS: number) =>
    ({ kind, itemId: `${kind}-${createdAtS}`, createdAtS }) as unknown as Bubble;
  const filed = (ticketId: string, filedAt: number) => ({
    ticketId,
    projectId: "b",
    title: ticketId,
    source: "Gmail",
    filedAt,
  });

  it("places each line before the first bubble stamped after it, else at the end", () => {
    const out = withFiledTaskBubbles(
      [bubble("user", 100), bubble("assistant", 200)],
      [filed("early", 150), filed("late", 500)],
    );
    expect(out.map((item) => ("itemId" in item ? item.itemId : null))).toEqual([
      "user-100",
      "filed_task:early",
      "assistant-200",
      "filed_task:late",
    ]);
  });

  it("returns the same bubbles when no task was filed", () => {
    const bubbles = [bubble("user", 100)];
    expect(withFiledTaskBubbles(bubbles, [])).toBe(bubbles);
  });

  it("keeps a line for a task filed before the first page as the first row", () => {
    const out = withFiledTaskBubbles([bubble("user", 300)], [filed("old", 50)]);
    expect(out.map((item) => ("itemId" in item ? item.itemId : null))).toEqual([
      "filed_task:old",
      "user-300",
    ]);
  });

  it("leaves out a line older than the oldest loaded bubble while history is unloaded", () => {
    const bubbles = [bubble("user", 300), bubble("assistant", 400)];
    const out = withFiledTaskBubbles(bubbles, [filed("older", 200), filed("loaded", 350)], true);
    expect(out.map((item) => ("itemId" in item ? item.itemId : null))).toEqual([
      "user-300",
      "filed_task:loaded",
      "assistant-400",
    ]);
  });

  it("keeps a line older than the oldest loaded bubble once all history is loaded", () => {
    const out = withFiledTaskBubbles([bubble("user", 300)], [filed("older", 200)], false);
    expect(out[0]).toMatchObject({ kind: "filed_task", ticketId: "older" });
  });

  it("places an appended line before a trailing compaction indicator", () => {
    const compacting = { kind: "compaction_loading", itemId: "compacting" } as unknown as Bubble;
    const out = withFiledTaskBubbles([bubble("user", 100), compacting], [filed("late", 500)]);
    expect(out.map((item) => ("itemId" in item ? item.itemId : null))).toEqual([
      "user-100",
      "filed_task:late",
      "compacting",
    ]);
  });
});

describe("oldestStampedBlockS", () => {
  it("reads the first stamped block, falling back to the client stamp", () => {
    expect(
      oldestStampedBlockS([
        { ctx: {} },
        { ctx: { clientCreatedAtS: 40 } },
        { ctx: { createdAtS: 90 } },
      ]),
    ).toBe(40);
    expect(oldestStampedBlockS([{ ctx: {} }])).toBeNull();
  });
});
