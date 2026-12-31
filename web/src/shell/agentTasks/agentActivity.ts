// What an agent chat's activity tray shows: the agent's running tasks, the automations that
// watch a source for it, and the tasks those automations just filed.

import type { GlobalTask } from "@/lib/globalTasksApi";
import type { Bubble } from "@/lib/renderItems";
import { OMNI_AGENT_THREAD_LABEL } from "@/lib/omniAgentsApi";
import { relativeTime } from "@/lib/relativeTime";
import { normalizeRuleText } from "@/lib/scheduleBuilder";
import type { ScheduledTask, ScheduledTaskRun } from "@/lib/scheduledTasksApi";
import {
  decodeTriggerPrompt,
  isTriggerPrompt,
  slackChannels,
  slackTriggerChannels,
  TRIGGER_TEMPLATES,
  type TriggerSource,
  triggerPromptSource,
  triggerServiceName,
} from "@/components/scheduled/triggerTemplates";

/** The label the server gives a session that works a task; its value is that task's id. */
export const TICKET_WORKER_LABEL_KEY = "omnigent.factory_ticket_worker";
/** How long a task an automation filed stays "just filed" in the tray. */
export const JUST_FILED_MS = 24 * 60 * 60 * 1000;

/** A session as the tray reads it: which board it belongs to and its labels. */
interface SessionLabels {
  projectId?: string | null;
  labels?: Record<string, string> | null;
}

/**
 * The agent whose board a chat is, or null for a chat that isn't an agent's thread. An agent's
 * thread carries the agent's id as a label, and its project is the agent's board.
 */
export function agentBoardOfSession(session: SessionLabels | null | undefined): string | null {
  const agent = session?.labels?.[OMNI_AGENT_THREAD_LABEL];
  return agent ? (session?.projectId ?? agent) : null;
}

/**
 * A watch: an automation set up from a trigger template, which polls its source for new items
 * and continues one session. The same test as the server's `is_trigger_automation`.
 */
export function isWatchAutomation(task: ScheduledTask): boolean {
  return task.sessionMode === "continue" && isTriggerPrompt(task.prompt);
}

/** Words that say an automation reads a source, rather than posts to it. */
const READ_VERBS =
  "check|checks|checking|watch|watches|watching|monitor|monitors|monitoring|scan|scans|" +
  "triage|triages|read|reads|review|reviews|sweep|look (?:through|at|over)|go through";
/** Words that follow a source in a watch's name, as in "Slack watch". */
const WATCH_NOUNS = "watch|watcher|monitor|check|triage|sweep|scan";

/**
 * Each source, with what finds where a text reads it: "check my Slack", or "Slack watch". A
 * text that only posts to a service, as in "post the summary to Slack", doesn't read it.
 */
const SOURCE_READS: readonly [TriggerSource, RegExp][] = (
  Object.keys(TRIGGER_TEMPLATES) as TriggerSource[]
).map((source) => {
  const name = triggerServiceName(source).replace(" ", "\\s+");
  return [
    source,
    new RegExp(
      `\\b(?:${READ_VERBS})\\b[^.\\n]{0,40}?\\b${name}\\b|\\b${name}\\s+(?:${WATCH_NOUNS})\\b`,
      "i",
    ),
  ];
});

/** Whether a rule repeats, unlike a one-time COUNT=1 run. */
function isRecurringRule(rrule: string | null | undefined): boolean {
  if (rrule == null) return false;
  return !/(^|;)COUNT=1(;|$)/.test(normalizeRuleText(rrule));
}

/**
 * The source a scheduled watch checks: a recurring automation that isn't a trigger, is armed or
 * running, and reads a source service, by its name first and then its prompt. Checking Slack on
 * a schedule is watching it, as a trigger is. Null for any other automation.
 */
export function scheduledWatchSource(task: ScheduledTask): TriggerSource | null {
  if (isTriggerPrompt(task.prompt) || !isRecurringRule(task.rrule)) return null;
  // A paused or finished schedule checks nothing any more.
  if (task.nextRunAt == null && !isScheduledRunRunning(task)) return null;
  for (const text of [task.name, task.prompt]) {
    let first: { source: TriggerSource; at: number } | null = null;
    for (const [source, reads] of SOURCE_READS) {
      const at = text.search(reads);
      if (at >= 0 && (first === null || at < first.at)) first = { source, at };
    }
    if (first !== null) return first.source;
  }
  return null;
}

/**
 * How many sources a scheduled watch reads, across its name and prompt: a sweep of several
 * reads more than one. Zero for an automation that isn't a scheduled watch.
 */
export function scheduledWatchSourceCount(task: ScheduledTask): number {
  if (scheduledWatchSource(task) === null) return 0;
  const text = `${task.name}\n${task.prompt}`;
  return SOURCE_READS.filter(([, reads]) => reads.test(text)).length;
}

function isScheduledRunRunning(task: ScheduledTask): boolean {
  return task.lastRunStatus === "running" || task.lastRunStatus === "starting";
}

/** Whether an automation reads a source for its agent: a watch, trigger or scheduled. */
export function isSourceWatch(task: ScheduledTask): boolean {
  return isWatchAutomation(task) || scheduledWatchSource(task) !== null;
}

/**
 * The automations an agent's board has, from the caller's list: its trigger automations, and the
 * scheduled ones on its board that are armed or running, whether they watch a source or not.
 */
export function automationsOfAgent(boardId: string, automations: readonly ScheduledTask[]) {
  return automations.filter((task) => {
    if (isWatchAutomation(task)) return task.omniAgentId === boardId;
    // A paused, finished or unscheduled one does nothing now, so it gets no chip.
    if (task.nextRunAt == null && !isScheduledRunRunning(task)) return false;
    return task.omniAgentId == null ? task.projectId === boardId : task.omniAgentId === boardId;
  });
}

/** The watches an agent's board files: its automations that read a source. */
export function watchesOfAgent(boardId: string, automations: readonly ScheduledTask[]) {
  return automationsOfAgent(boardId, automations).filter(isSourceWatch);
}

/** The source template a watch reads, or null for a prompt that names none. */
export function watchSourceOf(task: ScheduledTask) {
  const source = triggerPromptSource(task.prompt) ?? scheduledWatchSource(task);
  return source === null ? null : TRIGGER_TEMPLATES[source];
}

/** When a watch last checked its source: a scheduled watch checks it each time it runs. */
export function watchCheckedAt(task: ScheduledTask): number | null {
  if (task.lastCheckedAt != null) return task.lastCheckedAt;
  return isWatchAutomation(task) ? null : task.lastRunAt;
}

/**
 * Whether an automation's run is going: a trigger checks while the server says it does, and a
 * scheduled one while its last run starts or runs. The tray's spinners and the sidebar's read it.
 */
export function isAutomationRunning(task: ScheduledTask): boolean {
  if (task.checking === true) return true;
  return !isWatchAutomation(task) && isScheduledRunRunning(task);
}

/** Most code points a watch chip's label shows, before it is cut short with an ellipsis. */
const WATCH_LABEL_MAX = 24;

/** An automation chip's label: the automation's own name, cut short to fit a chip. */
export function automationChipLabel(task: ScheduledTask): string {
  return truncateLabel(task.name, WATCH_LABEL_MAX);
}

/** Cuts text to at most `max` code points, ending with an ellipsis when it is cut. */
export function truncateLabel(text: string, max: number): string {
  const chars = Array.from(text);
  return chars.length > max ? `${chars.slice(0, max - 1).join("")}…` : text;
}

/**
 * A watch chip's source label: the service, e.g. "PagerDuty", or a Slack watch's channel, e.g.
 * "#general", with "+N" when it names more channels. A Slack watch with no named channel, such as
 * a direct message, takes the service name. A prompt with no known source falls back to the
 * automation's own name. Every label is capped at WATCH_LABEL_MAX code points.
 */
export function watchSourceLabel(task: ScheduledTask): string {
  const source = watchSourceOf(task);
  if (source === null) return truncateLabel(task.name, WATCH_LABEL_MAX);
  const config = decodeTriggerPrompt(task.prompt);
  const channels = config === null ? null : slackTriggerChannels(config);
  if (channels !== null) {
    // An ID names a channel with no readable name, so only the named channels are shown.
    const named = channels
      .map((channel) => slackChannels(channel))
      .filter((c) => c.startsWith("#"));
    if (named.length > 0) {
      const more = named.length > 1 ? ` +${named.length - 1}` : "";
      return truncateLabel(named[0], WATCH_LABEL_MAX - more.length) + more;
    }
  }
  return triggerServiceName(source.source);
}

/**
 * A watch chip's accessible name: its full name, then what it is doing. A running check reads
 * "checking", a check that just finished reads "checked just now", and otherwise the name says
 * how long ago it was checked. A missing or empty age leaves the bare name.
 */
export function watchAccessibleName(name: string, age: string | null, checking: boolean): string {
  if (checking) return `${name}, checking`;
  if (!age) return name;
  return age === "now" ? `${name}, checked just now` : `${name}, checked ${age} ago`;
}

/** The short age a watch was last checked, e.g. "2m", or null before its first check. */
export function checkedAgeLabel(lastCheckedAt: number | null | undefined, nowMs: number) {
  if (lastCheckedAt == null) return null;
  return relativeTime(lastCheckedAt * 1000, nowMs);
}

/** "just now", "12 min ago", "3 h ago" or "2 d ago", for when a running task started. */
export function startedAgoLabel(startedAtMs: number, nowMs: number): string {
  const minutes = Math.floor(Math.max(0, nowMs - startedAtMs) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.floor(hours / 24)} d ago`;
}

// A sub-task's workers are stopped only while its live worker runs; a sub-task that spins
// with no live worker has none to stop or to time from.
function isRunningSubTask(sub: GlobalTask): boolean {
  return sub.running === true && sub.state !== "done";
}

/**
 * The tasks the tray shows as running: the ones the server says spin, a parent among them while
 * one of its sub-tasks does.
 */
export function runningTasksOf(rows: readonly GlobalTask[]): GlobalTask[] {
  return rows.filter((row) => row.state !== "done" && row.spinning === true);
}

/** A session that may be a worker of a task, and the task it was listed under. */
export interface WorkerRef {
  sessionId: string;
  ticketId: string;
  /** Whether the list reports that task as running, as the chip reads it. */
  listedRunning: boolean;
}

/**
 * The sessions linked to a running task and to its running sub-tasks, each with the task it
 * was listed under, each task's newest link first. A session linked to two of them is listed
 * under both; the one its worker label names is its task.
 */
export function workerSessionsOf(row: GlobalTask): WorkerRef[] {
  const refs: WorkerRef[] = [];
  const add = (ticket: GlobalTask, listedRunning: boolean) => {
    for (const sessionId of ticket.worker_session_ids ?? []) {
      refs.push({ sessionId, ticketId: ticket.id, listedRunning });
    }
  };
  add(row, row.running === true && row.state !== "done");
  for (const sub of row.sub_tasks ?? []) {
    if (isRunningSubTask(sub)) add(sub, true);
  }
  return refs;
}

/** The distinct sessions of *refs*, in order. */
export function workerSessionIds(refs: readonly WorkerRef[]): string[] {
  return [...new Set(refs.map((ref) => ref.sessionId))];
}

/**
 * Whether a session is the worker of *ticketId*, as the server labels it. The worker list is a
 * sample of a task's newest links, which can include a chat that isn't a worker, so a Stop
 * checks this label before it stops anything.
 */
export function isTicketWorkerOf(session: SessionLabels, ticketId: string): boolean {
  return session.labels?.[TICKET_WORKER_LABEL_KEY] === ticketId;
}

/** A linked session as the hover card reads it. */
interface WorkerSession extends SessionLabels {
  status: string;
  backgroundWorkRunning?: boolean;
  archived?: boolean;
  createdAt: number;
}

/**
 * Whether a session reads as working: a turn runs or waits on its background agents, or
 * background work such as a shell outlives an idle turn on a live runner.
 */
export function isWorkingSession(session: WorkerSession): boolean {
  return (
    session.status === "running" ||
    session.status === "waiting" ||
    session.backgroundWorkRunning === true
  );
}

/** A session doing a task's running work, and the task it is listed under. */
interface RunningWorker {
  ref: WorkerRef;
  session: WorkerSession;
}

/**
 * The sessions doing the running work of the tasks the list reports as running, given each
 * session as read (absent when it isn't read). An archived session never is.
 *
 * A working session is, when any task it's listed under is reported running; it accounts for
 * every such task. The list can also report a task as running while none of its sessions reads
 * as working, e.g. when its runner's report is newer than the snapshot. Then, once all of that
 * task's sessions are read, its newest labelled worker is: an older one was replaced. Pass
 * `fallback: false` when the list may be stale, so no idle worker is taken.
 */
export function runningWorkers(
  refs: readonly WorkerRef[],
  sessions: ReadonlyMap<string, WorkerSession | undefined>,
  { fallback = true }: { fallback?: boolean } = {},
): RunningWorker[] {
  const usable = (sessionId: string) => {
    const session = sessions.get(sessionId);
    return session && !session.archived ? session : undefined;
  };
  const found: RunningWorker[] = [];
  const accounted = new Set<string>();
  for (const sessionId of workerSessionIds(refs)) {
    const session = usable(sessionId);
    if (!session || !isWorkingSession(session)) continue;
    const listed = refs.filter((ref) => ref.sessionId === sessionId);
    const running = listed.filter((ref) => ref.listedRunning);
    if (running.length === 0) continue;
    for (const ref of running) accounted.add(ref.ticketId);
    // Stopped under the task its worker label names, else the first running one it's under.
    const ref = running.find((item) => isTicketWorkerOf(session, item.ticketId)) ?? running[0];
    found.push({ ref, session });
  }
  if (!fallback) return found;
  const runningTickets = new Set(
    refs.filter((ref) => ref.listedRunning).map((ref) => ref.ticketId),
  );
  for (const ticketId of runningTickets) {
    if (accounted.has(ticketId)) continue;
    // In the task's own link order, newest first.
    const listed = refs.filter((ref) => ref.ticketId === ticketId);
    if (listed.some((ref) => sessions.get(ref.sessionId) === undefined)) continue;
    const newest = listed.find((ref) => {
      const session = usable(ref.sessionId);
      return session !== undefined && isTicketWorkerOf(session, ticketId);
    });
    const session = newest && usable(newest.sessionId);
    if (newest && session) found.push({ ref: newest, session });
  }
  return found;
}

/**
 * When a running task's work started, in ms: the earliest start of the sessions doing the
 * running work of the task and its running sub-tasks. Null when none is read yet.
 */
export function runningWorkStartedAt(
  refs: readonly WorkerRef[],
  sessions: ReadonlyMap<string, WorkerSession | undefined>,
): number | null {
  const starts = runningWorkers(refs, sessions).map(({ session }) => session.createdAt * 1000);
  return starts.length ? Math.min(...starts) : null;
}

/**
 * The sessions Stop stops: those doing a running task's work that the server labels as the
 * worker of that task. Stopping a session ends its background work too.
 */
export function workersToStop(
  refs: readonly WorkerRef[],
  sessions: ReadonlyMap<string, WorkerSession | undefined>,
  options: { fallback?: boolean } = {},
): string[] {
  return runningWorkers(refs, sessions, options).flatMap(({ ref, session }) =>
    isTicketWorkerOf(session, ref.ticketId) ? [ref.sessionId] : [],
  );
}

/**
 * The tasks a watch's runs filed on the agent's board in the last day. A run that only added to
 * a task that was already open did not file a new one, so it doesn't count.
 */
export function tasksFiledByWatches(
  runsByWatch: readonly (readonly ScheduledTaskRun[])[],
  boardId: string,
  nowMs: number,
): Set<string> {
  const filed = new Set<string>();
  const since = nowMs - JUST_FILED_MS;
  for (const runs of runsByWatch) {
    for (const run of runs) {
      const ticket = run.agentTicket;
      if (!ticket || ticket.added || ticket.projectId !== boardId) continue;
      if (run.scheduledAt * 1000 < since) continue;
      filed.add(ticket.id);
    }
  }
  return filed;
}

/** A task a watch filed on the agent's board, as the chat's transcript shows its line. */
export interface WatchFiledTask {
  ticketId: string;
  projectId: string;
  title: string;
  /** The source the watch reads, e.g. "Gmail" or "#bugs". */
  source: string;
  /** Epoch seconds the run that filed the task was scheduled. */
  filedAt: number;
}

/**
 * The tasks each watch's runs filed on its agent's board, oldest first. A run that only added to
 * an open task, or whose task was deleted, files nothing here; a task made by hand has no run.
 */
export function watchFiledTasksOf(
  watches: readonly ScheduledTask[],
  runsByWatch: readonly (readonly ScheduledTaskRun[])[],
): WatchFiledTask[] {
  const filed = new Map<string, WatchFiledTask>();
  watches.forEach((watch, index) => {
    const source = watchSourceLabel(watch);
    for (const run of runsByWatch[index] ?? []) {
      const ticket = run.agentTicket;
      if (!ticket || ticket.added || !ticket.title || ticket.projectId !== watch.omniAgentId) {
        continue;
      }
      const earlier = filed.get(ticket.id);
      if (earlier && earlier.filedAt <= run.scheduledAt) continue;
      filed.set(ticket.id, {
        ticketId: ticket.id,
        projectId: ticket.projectId,
        title: ticket.title,
        source,
        filedAt: run.scheduledAt,
      });
    }
  });
  return [...filed.values()].sort((a, b) => a.filedAt - b.filedAt);
}

/** When a transcript bubble was sent or started, in epoch seconds, or null when none is stamped. */
function bubbleTimeS(bubble: Bubble): number | null {
  if (
    bubble.kind === "user" ||
    bubble.kind === "assistant" ||
    bubble.kind === "compaction_loading"
  ) {
    return bubble.createdAtS ?? null;
  }
  return null;
}

/**
 * When the oldest loaded item was sent or started, in epoch seconds, or null when none is
 * stamped. The chat's first block is the oldest loaded one, so this reads from the front.
 */
export function oldestStampedBlockS(
  blocks: readonly { ctx: { createdAtS?: number; clientCreatedAtS?: number } }[],
): number | null {
  for (const block of blocks) {
    const time = block.ctx.createdAtS ?? block.ctx.clientCreatedAtS;
    if (time !== undefined) return time;
  }
  return null;
}

/**
 * The transcript's bubbles with each task's line placed in time order: before the first bubble
 * stamped later than the task was filed, else at the end, ahead of any trailing compaction
 * indicator. While older history is unloaded, a line older than the oldest loaded bubble is left
 * out, since it belongs with that history when its page loads. Returns the same array when no
 * line is due.
 */
export function withFiledTaskBubbles(
  bubbles: readonly Bubble[],
  tasks: readonly WatchFiledTask[],
  hasMoreHistory = false,
): Bubble[] {
  if (tasks.length === 0) return bubbles as Bubble[];
  let oldestLoadedS: number | undefined;
  if (hasMoreHistory) {
    for (const bubble of bubbles) {
      const time = bubbleTimeS(bubble);
      if (time !== null) {
        oldestLoadedS = time;
        break;
      }
    }
  }
  const out = bubbles.slice();
  let added = false;
  for (const task of tasks) {
    if (oldestLoadedS !== undefined && task.filedAt < oldestLoadedS) continue;
    const line: Bubble = {
      kind: "filed_task",
      itemId: `filed_task:${task.ticketId}`,
      ticketId: task.ticketId,
      projectId: task.projectId,
      title: task.title,
      source: task.source,
      filedAt: task.filedAt,
    };
    added = true;
    const at = out.findIndex((bubble) => {
      const time = bubbleTimeS(bubble);
      return time !== null && time > task.filedAt;
    });
    if (at >= 0) {
      out.splice(at, 0, line);
      continue;
    }
    let end = out.length;
    while (end > 0 && out[end - 1]!.kind === "compaction_loading") end--;
    out.splice(end, 0, line);
  }
  return added ? out : (bubbles as Bubble[]);
}
