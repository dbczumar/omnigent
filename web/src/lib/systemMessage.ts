// Detects and parses the `[System: ...]` user-role messages the runtime
// injects into conversations (task completion/failure/cancellation,
// timer firings, terminal-idle notifications, sub-agent wake notices).
// These are sent as
// role="user" because OpenAI-style chat formats lack a mid-conversation
// system-event role; the UI re-classifies them so they render as muted
// markers instead of normal user bubbles.

import type { MessageContentBlock } from "@/lib/blocks";
import { isTextBlock } from "@/lib/blocks";

const TEAMMATE_MESSAGE_RE =
  /^<teammate-message\s+[^>]*\bteammate_id="[^"]+"[^>]*>[\s\S]*?<\/teammate-message>/;
const AGENT_MESSAGE_RE = /^<agent-message\s+[^>]*\bfrom="[^"]+"[^>]*>[\s\S]*?<\/agent-message>/;
const TEAMMATE_MESSAGE_PREFIXES = [
  "Another Claude session sent a message:\n",
  "Another Claude session sent a message while you were working:\n",
  "A peer session sent a message while you were working:\n",
];
const TEAMMATE_DELIVERY_GUIDANCE = [
  "This came from another Claude session — not typed by your user,",
  'That "other Claude session" is an agent working inside this same session —',
];

/** Recognize older Claude task/team context that was persisted without is_meta. */
export function isClaudeAgentMessageContent(content: MessageContentBlock[]): boolean {
  if (content.some((block) => block.type !== "input_text")) return false;
  const texts = content.map((block) => ("text" in block ? block.text.trim() : "")).filter(Boolean);
  return texts.length > 0 && texts.every(isClaudeAgentMessageText);
}

function isClaudeAgentMessageText(text: string): boolean {
  if (isClaudeTaskNotificationText(text)) {
    return /<summary>\s*Agent\b/.test(text) || /<result>[\s\S]*<\/result>/.test(text);
  }
  const prefix = TEAMMATE_MESSAGE_PREFIXES.find((candidate) => text.startsWith(candidate));
  let remaining = prefix ? text.slice(prefix.length).trimStart() : text;
  let match = TEAMMATE_MESSAGE_RE.exec(remaining) ?? AGENT_MESSAGE_RE.exec(remaining);
  if (!match) return false;
  while (match) {
    remaining = remaining.slice(match[0].length).trimStart();
    if (!remaining) return true;
    match = TEAMMATE_MESSAGE_RE.exec(remaining) ?? AGENT_MESSAGE_RE.exec(remaining);
  }
  // Peer wrappers can append native delivery instructions after the envelopes.
  return Boolean(
    prefix && TEAMMATE_DELIVERY_GUIDANCE.some((guidance) => remaining.startsWith(guidance)),
  );
}

export type SystemMessageKind =
  | "task_completed"
  | "task_failed"
  | "task_cancelled"
  | "timer_fired"
  | "terminal_idle"
  | "session_resumed"
  | "subagent_wake"
  | "interrupted"
  | "reminder"
  | "watch_notice"
  | "host_note"
  | "generic";

export interface ParsedSystemMessage {
  kind: SystemMessageKind;
  /** Human-readable label, no opaque ids. e.g. "Sub-agent completed". */
  label: string;
  /** Everything after the header line. Empty for headers without a body. */
  body: string;
  /** Reminder fire time, epoch seconds in UTC. Set only for kind "reminder". */
  reminderAt?: number;
  /** The reminder's optional title. Set only for kind "reminder". */
  reminderTitle?: string;
}

const HEADER_RE = /^\[System: (.+)\]$/;
// Claude Code's own interrupt record (Escape), mirrored from its transcript.
// Not a `[System: ...]` marker, but we re-classify it the same way: a muted
// "Interrupted" indicator instead of a raw user bubble. Keep this exact so a
// user's bracketed question such as `[Request interrupted by user?]` still
// renders as normal text.
const INTERRUPT_RE = /^\[Request interrupted by user(?: for tool use)?\]$/;
const TASK_RE = /^task (\S+) \((tool|sub_agent|client_tool)\) (completed|failed|cancelled)$/;
const TIMER_RE = /^timer (\S+) fired$/;
const TERMINAL_RE = /^terminal (\S+) is idle$/;
// Reminders (omnigent/runner/tool_dispatch.py's sys_reminder_set) fire as
// role=user with their own header, not a `[System: ...]` one: the titled
// header carries the reminder's optional title, the legacy one matches what
// earlier servers sent. The fire time is whole-minute UTC, so it parses as a
// UTC date-time without a timezone guess.
const REMINDER_RE = /^\[Reminder set for (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC\]$/;
const TITLED_REMINDER_RE = /^\[Reminder: (.+) — set for (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC\]$/;
const SUBAGENT_WAKE_RE =
  /^sub-agent .+ finished \((completed|failed|cancelled)\) — (?:\d+ )?results? waiting in inbox\. Call sys_read_inbox to collect\.$/;

/** Origin the server alone stamps on its failure watch's notes; see FAILURE_WATCH_ORIGIN. */
export const FAILURE_WATCH_ORIGIN = "failure_watch";

// The failure watch's notes to an agent about a stalled task or worker. The body is the
// agent's instructions and fenced task data, not something the person should read. The text
// alone never makes one: a typed or pasted copy stays the person's own message.
const WATCH_NOTICE_RE =
  /^(?:(?:Hand-off not started|Task not started) after \d+ min|Session restarted|Worker down)$/;

// Claude Code's background-task wake, re-labelled by the client from the raw
// `<task-notification>` block the CLI injects (see `claudeTaskNotificationMarker`).
const BACKGROUND_TASK_RE = /^background task (\S+) (completed|failed|cancelled|finished)$/;
const TASK_NOTIFICATION_MARKERS = ["<task-notification>", "<task-id>", "</task-notification>"];

// The host's record of a turn it stopped or other host event. It is posted as role=user with no
// origin, so the header is its only provenance, and the match stays exact like the reminders'.
const HOST_NOTE_RE = /^\[Host note: (.+)\]$/;
const HOST_NOTE_CUT_RE = /^cut by a restart\b/;

// What a Claude peer wake leaves in the chat; must match PEER_MESSAGE_WAKE_TEXT in
// omnigent/harnesses/claude_native/__init__.py. Agent chats hide it (see Transcript).
export const PEER_MESSAGE_WAKE_TEXT = "[System: Message from another session]";

// The turn boundary the Claude bridge writes when output resumes after a stopped turn; must
// match _SCHEDULED_WAKE_MARKER_TEXT in omnigent/harnesses/claude_native/bridge.py. Agent chats
// hide it like the peer wake: it's no message the person sent.
export const SCHEDULED_WAKE_TEXT = "[System: scheduled prompt fired]";

const TASK_KIND_LABEL: Record<string, string> = {
  tool: "Tool",
  sub_agent: "Sub-agent",
  client_tool: "Client tool",
};

export function parseSystemMessage(
  text: string,
  options: { origin?: string } = {},
): ParsedSystemMessage | null {
  const newlineIdx = text.indexOf("\n");
  const firstLine = newlineIdx === -1 ? text : text.slice(0, newlineIdx);
  const body = newlineIdx === -1 ? "" : text.slice(newlineIdx + 1);

  if (firstLine === "[System: session resumed]") {
    return { kind: "session_resumed", label: "Session resumed", body };
  }

  if (INTERRUPT_RE.test(firstLine)) {
    return { kind: "interrupted", label: "Interrupted", body: "" };
  }

  const reminder = parseReminderHeader(text);
  if (reminder) return reminder;

  const hostNote = HOST_NOTE_RE.exec(firstLine);
  if (hostNote) return parseHostNote(hostNote[1]!, body);

  const headerMatch = HEADER_RE.exec(firstLine);
  if (!headerMatch) return null;
  const inner = headerMatch[1];

  // The runner synthesizes `[System: interrupted]` for codex-native (which
  // writes no interrupt record of its own); render it the same as Claude's.
  if (inner === "interrupted") {
    return { kind: "interrupted", label: "Interrupted", body };
  }

  const taskMatch = TASK_RE.exec(inner);
  if (taskMatch) {
    const [, taskId, taskKind, status] = taskMatch;
    const kindLabel = TASK_KIND_LABEL[taskKind] ?? taskKind;
    if (status === "completed") {
      return {
        kind: "task_completed",
        label: `${kindLabel} ${taskId} completed`,
        body,
      };
    }
    if (status === "failed") {
      return {
        kind: "task_failed",
        label: `${kindLabel} ${taskId} failed`,
        body,
      };
    }
    return {
      kind: "task_cancelled",
      label: `${kindLabel} ${taskId} cancelled`,
      body: "",
    };
  }
  const backgroundMatch = BACKGROUND_TASK_RE.exec(inner);
  if (backgroundMatch) {
    const status = backgroundMatch[2] ?? "finished";
    const kind: SystemMessageKind =
      status === "completed"
        ? "task_completed"
        : status === "failed"
          ? "task_failed"
          : status === "cancelled"
            ? "task_cancelled"
            : "generic";
    return { kind, label: `Background task ${status}`, body };
  }
  const timerMatch = TIMER_RE.exec(inner);
  if (timerMatch) {
    return {
      kind: "timer_fired",
      label: `Timer ${timerMatch[1]} fired`,
      body,
    };
  }
  const terminalMatch = TERMINAL_RE.exec(inner);
  if (terminalMatch) {
    return {
      kind: "terminal_idle",
      label: `Terminal ${terminalMatch[1]} idle`,
      body: "",
    };
  }
  if (SUBAGENT_WAKE_RE.test(inner)) {
    return {
      kind: "subagent_wake",
      label: "Sub-agent result ready",
      body,
    };
  }
  if (WATCH_NOTICE_RE.test(inner)) {
    return options.origin === FAILURE_WATCH_ORIGIN
      ? { kind: "watch_notice", label: inner, body: "" }
      : null;
  }
  // Known prefix, unknown pattern — still treat as a system marker so new
  // producers get the muted styling without an web change.
  return { kind: "generic", label: inner, body };
}

/** A host note's text is its header's inner text plus any lines after it. */
function parseHostNote(note: string, rest: string): ParsedSystemMessage {
  const label = HOST_NOTE_CUT_RE.test(note) ? "Interrupted by an update" : "Host note";
  return { kind: "host_note", label, body: rest ? `${note}\n${rest}` : note };
}

/** Whole-minute UTC stamp in a reminder header, as epoch seconds. */
function reminderEpochSeconds(utcStamp: string): number {
  return Date.parse(`${utcStamp.replace(" ", "T")}:00Z`) / 1000;
}

/**
 * Parse a fired reminder's header, which (unlike the `[System: ...]` markers
 * above) carries no runtime metadata on the message to gate on — the header
 * text is the only provenance, so a user typing it exactly re-classifies too.
 * Both the titled header ``[Reminder: <title> — set for <time> UTC]`` and the
 * legacy untitled one parse; the title never holds ``]`` or a newline, which
 * ``reminder_title`` on the server strips.
 */
export function parseReminderHeader(text: string): ParsedSystemMessage | null {
  const newlineIdx = text.indexOf("\n");
  const firstLine = newlineIdx === -1 ? text : text.slice(0, newlineIdx);
  const body = newlineIdx === -1 ? "" : text.slice(newlineIdx + 1);
  const titledMatch = TITLED_REMINDER_RE.exec(firstLine);
  if (titledMatch) {
    return {
      kind: "reminder",
      label: "Reminder",
      body,
      reminderAt: reminderEpochSeconds(titledMatch[2] ?? ""),
      reminderTitle: titledMatch[1],
    };
  }
  const match = REMINDER_RE.exec(firstLine);
  if (match) {
    return {
      kind: "reminder",
      label: "Reminder",
      body,
      reminderAt: reminderEpochSeconds(match[1] ?? ""),
    };
  }
  return null;
}

// Matches ChatPage's inline "[Attached: …]" marker stripper; the header check
// must see the same text extraction the bubble render uses.
const ATTACHED_RE = /\[Attached(?: file)?:\s*([^\]]*)\]\s*/g;

/** `text` without the "[Attached: …]" markers a native executor adds for uploads. */
export function withoutAttachedMarkers(text: string): string {
  return text.replace(ATTACHED_RE, "").trim();
}

/**
 * True when a user-role message is actually a runtime `[System: …]` marker
 * (task/timer/sub-agent notice, interrupt record) rather than a real user
 * turn. Shared by the transcript's turn derivation and the rail's eager
 * history loader so both agree on what counts as a rail tick — a mismatch
 * (loader counting markers the rail drops) can wedge the rail hidden.
 *
 * :param content: A user message block's content array.
 * :returns: ``true`` for a system marker, ``false`` for a real user message.
 */
function parseSystemUserContent(content: MessageContentBlock[]): ParsedSystemMessage | null {
  const hasAttachments = content.some((c) => c.type === "input_image" || c.type === "input_file");
  if (hasAttachments) return null;
  const text = withoutAttachedMarkers(
    content
      .filter(isTextBlock)
      .map((c) => c.text)
      .join(""),
  );
  return parseSystemMessage(text);
}

export function isSystemUserContent(content: MessageContentBlock[]): boolean {
  return parseSystemUserContent(content) !== null;
}

/** The marker a runner leaves where the person stopped a turn. */
export function isInterruptMarkerContent(content: MessageContentBlock[]): boolean {
  return parseSystemUserContent(content)?.kind === "interrupted";
}

/**
 * Whether ``text`` is the ``<task-notification>`` block Claude Code injects as
 * a user-role entry when a background task finishes.
 *
 * :param text: One user message text block.
 * :returns: ``true`` for a task notification, ``false`` otherwise.
 */
export function isClaudeTaskNotificationText(text: string): boolean {
  const trimmed = text.trim();
  return (
    /^<task-notification>[\s\S]*<\/task-notification>$/.test(trimmed) &&
    TASK_NOTIFICATION_MARKERS.every((marker) => trimmed.includes(marker))
  );
}

/**
 * Re-label a Claude Code ``<task-notification>`` block as a ``[System: …]``
 * marker. Claude resumes on the notification with no human message in
 * between; the marker keeps that resume visible as a turn boundary, so the
 * answer Claude had already finished is not folded into the follow-up work.
 *
 * :param text: One user message text block.
 * :returns: Marker text (header plus the notification's summary as the
 *   body), or ``null`` when ``text`` is not a task notification.
 */
export function claudeTaskNotificationMarker(text: string): string | null {
  if (!isClaudeTaskNotificationText(text)) return null;
  // The header regex takes the id as one token; an id with inner whitespace
  // would otherwise stop the marker parsing as a background task.
  const rawId = /<task-id>([^<]*)<\/task-id>/.exec(text)?.[1]?.trim() ?? "";
  const taskId = rawId !== "" && !/\s/.test(rawId) ? rawId : "unknown";
  const rawStatus = /<status>([^<]*)<\/status>/.exec(text)?.[1]?.trim().toLowerCase();
  const status =
    rawStatus === "completed" || rawStatus === "failed" || rawStatus === "cancelled"
      ? rawStatus
      : "finished";
  const summary = /<summary>([\s\S]*?)<\/summary>/.exec(text)?.[1]?.trim() ?? "";
  const header = `[System: background task ${taskId} ${status}]`;
  return summary ? `${header}\n${summary}` : header;
}

/**
 * System-marker content for a user message that is a Claude task notification.
 *
 * :param content: A user message block's content array.
 * :returns: One ``input_text`` block carrying the marker, or ``null`` for an
 *   ordinary user message.
 */
export function taskNotificationMarkerContent(
  content: MessageContentBlock[],
): MessageContentBlock[] | null {
  if (content.some((block) => !isTextBlock(block))) return null;
  if (isClaudeAgentMessageContent(content)) return null;
  if (content.some((block) => isTextBlock(block) && !isClaudeTaskNotificationText(block.text))) {
    return null;
  }
  for (const block of content) {
    if (!isTextBlock(block)) continue;
    const marker = claudeTaskNotificationMarker(block.text);
    if (marker !== null) return [{ type: "input_text", text: marker }];
  }
  return null;
}

// Must match UNATTENDED_RUN_NOTE in server/scheduled/fire.py. The browser contract
// uses the server's note to catch drift; unknown or modified notes stay visible.
export const AUTOMATION_CONTEXT_NOTE =
  "<omnigent-automation-context>\nNote: an Omnigent automation sent this message, and no one is watching this run. No one can answer questions, approve requests or give input, so work toward the goal above on your own. Don't ask questions, wait for confirmation or stop to request permission. When something is unclear, make a reasonable assumption only if it is easy to reverse and within the user's authorization. Record each assumption, its basis and how easily it can be changed. For decisions that are hard to reverse, involve significant trade-offs or would likely surprise the user, record the options and your recommendation, and defer the affected work. Continue independent work that does not depend on those decisions. If an action is denied or requires unavailable approval, skip that action and explain the blocker. Continue independent work and permitted alternatives. Do not change permission settings to get past the restriction. If you have the sys_journal tools, start by reading your journal with sys_journal_read; if the session has no plan, write one with sys_journal_write_plan (one step is fine); and before your final reply, write a status for each step you worked on with sys_journal_write_status. If the goal above asks for a reply of a set length or format, your final reply follows that. Otherwise, lead your final reply with unresolved decisions and assumptions, prioritizing those the user is most likely to want to change, then summarize what you did and anything you couldn't do.\n</omnigent-automation-context>";

// Notes earlier servers sent, still at the end of the messages that carried them.
// The first is also what trigger checks are still sent (see fire.py).
export const EARLIER_AUTOMATION_CONTEXT_NOTES: readonly string[] = [
  "<omnigent-automation-context>\nNote: an Omnigent automation sent this message, and no one is watching this run. No one can answer questions, approve requests or give input, so work toward the goal above on your own. Don't ask questions, wait for confirmation or stop to request permission. When something is unclear, make a reasonable assumption only if it is easy to reverse and within the user's authorization. Record each assumption, its basis and how easily it can be changed. For decisions that are hard to reverse, involve significant trade-offs or would likely surprise the user, record the options and your recommendation, and defer the affected work. Continue independent work that does not depend on those decisions. If an action is denied or requires unavailable approval, skip that action and explain the blocker. Continue independent work and permitted alternatives. Do not change permission settings to get past the restriction. If the goal above asks for a reply of a set length or format, your final reply follows that. Otherwise, lead your final reply with unresolved decisions and assumptions, prioritizing those the user is most likely to want to change, then summarize what you did and anything you couldn't do.\n</omnigent-automation-context>",
  "<omnigent-automation-context>\nNote: an Omnigent automation sent this message, and no one is watching this run. No one can answer questions, approve requests or give input, so work toward the goal above on your own. Don't ask questions, wait for confirmation or stop to request permission. When something is unclear, make a reasonable assumption only if it is easy to reverse and within the user's authorization. Record each assumption, its basis and how easily it can be changed. For decisions that are hard to reverse, involve significant trade-offs or would likely surprise the user, record the options and your recommendation, and defer the affected work. Continue independent work that does not depend on those decisions. If an action is denied or requires unavailable approval, skip that action and explain the blocker. Continue independent work and permitted alternatives. Do not change permission settings to get past the restriction. If you have the sys_journal tools, start by reading your journal with sys_journal_read; if the session has no plan, write one with sys_journal_write_plan (one step is fine); and before your final reply, write a status for each step you worked on with sys_journal_write_status. Lead your final reply with unresolved decisions and assumptions, prioritizing those the user is most likely to want to change, then summarize what you did and anything you couldn't do.\n</omnigent-automation-context>",
  "<omnigent-automation-context>\nNote: an Omnigent automation sent this message, and no one is watching this run. No one can answer questions, approve requests or give input, so work toward the goal above on your own. Don't ask questions, wait for confirmation or stop to request permission. When something is unclear, make a reasonable assumption only if it is easy to reverse and within the user's authorization. Record each assumption, its basis and how easily it can be changed. For decisions that are hard to reverse, involve significant trade-offs or would likely surprise the user, record the options and your recommendation, and defer the affected work. Continue independent work that does not depend on those decisions. If an action is denied or requires unavailable approval, skip that action and explain the blocker. Continue independent work and permitted alternatives. Do not change permission settings to get past the restriction. Lead your final reply with unresolved decisions and assumptions, prioritizing those the user is most likely to want to change, then summarize what you did and anything you couldn't do.\n</omnigent-automation-context>",
];

const AUTOMATION_CONTEXT_OPEN = "<omnigent-automation-context>\n";

// The opening of a note that starts with its run time, as unattended_run_note sends it.
const AUTOMATION_CONTEXT_OPENING =
  /\n\n<omnigent-automation-context>\n(?:(?:Run time|Scheduled occurrence time): \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z \(Unix time \d+\)\.\n)?$/;

/** Hide only a canonical suffix; arbitrary text inside matching tags stays visible. */
export function stripAutomationContext(text: string): string {
  const trimmed = text.trimEnd();
  for (const note of [AUTOMATION_CONTEXT_NOTE, ...EARLIER_AUTOMATION_CONTEXT_NOTES]) {
    const body = note.slice(AUTOMATION_CONTEXT_OPEN.length);
    if (!trimmed.endsWith(body)) continue;
    const head = trimmed.slice(0, -body.length);
    const opening = AUTOMATION_CONTEXT_OPENING.exec(head);
    if (opening) return head.slice(0, -opening[0].length);
  }
  return text;
}

// Must match agent_run_brief in omni_agents/automations.py. Its fixed lines are checked
// against that source by tests/omni_agents/test_agent_run_brief_sync.py.
const BRIEF_OPEN = "\n\n<omni-agent-automation>\nYou are handling this automation (";
const BRIEF_INTRO_TAIL =
  ") as yourself, the agent. Handle what it found. Do not post into anyone's chat with you.\n";
// Each run is unattended; briefs stored before these lines lack them.
const READ_ONLY_LINE =
  "Investigating is read-only: post to an outside service as the owner (a note, comment, " +
  "reply, message, issue or pull request) only if the person asked for that post. " +
  "Otherwise leave it out, and if a post would help, ask the owner one plain question in " +
  "your reply.\n";
// Briefs stored before this line lack it.
const ACT_ONLY_WHEN_ASKED_LINE =
  "Beyond reading and reporting, act on an outside service (a rollback, a restart, a " +
  "ticket or flag change) only where the person asked for that work or gave you a job " +
  "that covers it. Otherwise ask the owner one plain question in your reply.\n";
const TOOL_SEARCH_LINE =
  "Before you conclude that a service has no tools here, search for them with tool search " +
  "if your harness has it. If its MCP server is still connecting, wait and check again, for " +
  "up to two minutes in all; only then say the service is unreachable.\n";
// Only a run of an agent's sweep of every connected source has this line.
const SWEEP_LINE =
  "This is your sweep of every source your owner connected, whatever this automation's " +
  "instructions name. First call omni_sources_check, then check each source for what's new " +
  "since the previous run and needs your owner: one it lists as connected through what its " +
  "`via` names, any other with your own tools if they can read it. On GitHub, open pull " +
  "requests waiting on their review; on a calendar, invites still waiting on their reply; in " +
  "chat, messages that ask something of them; in mail, review requests from any code host and " +
  "mail that asks something of them; elsewhere, work for them. Each such item is " +
  "one item below: list it from what the source shows, without reading further into it, as " +
  "each gets its own task and run. Name any source you couldn't read.\n";
// Sweep runs saved before the line named mail.
const SWEEP_LINE_BEFORE_MAIL =
  "This is your sweep of every source your owner connected, whatever this automation's " +
  "instructions name. First call omni_sources_check, then check each source for what's new " +
  "since the previous run and needs your owner: one it lists as connected through what its " +
  "`via` names, any other with your own tools if they can read it. On GitHub, open pull " +
  "requests waiting on their review; on a calendar, invites still waiting on their reply; in " +
  "chat, messages that ask something of them; elsewhere, work for them. Each such item is " +
  "one item below: list it from what the source shows, without reading further into it, as " +
  "each gets its own task and run. Name any source you couldn't read.\n";
// Sweep runs saved before the line said how to list each item.
const SWEEP_LINE_BEFORE_LISTING =
  "This is your sweep of every source your owner connected, whatever this automation's " +
  "instructions name. First call omni_sources_check, then check each source it lists as " +
  "connected for what's new since the previous run and needs your owner: on GitHub, open " +
  "pull requests waiting on their review; on a calendar, invites still waiting on their " +
  "reply; in chat, messages that ask something of them; elsewhere, work for them. Each " +
  "such item is one item below. Name any source you couldn't read.\n";
// Briefs stored before runs were told to report a job they couldn't do lack this line.
const COULD_NOT_LINE =
  "If you couldn't do what this automation asks (something it needs is missing, " +
  "unreadable or unreachable), first report the run with sys_scheduled_run_report, " +
  "blocked or failed with a one-line reason, then end with an OUTCOME line saying what " +
  "stopped you.\n";
// A run in a fresh session is told of the automation's previous run; older briefs lack it.
const PREVIOUS_FIRST_RUN =
  "This is this automation's first run: no earlier run of it has finished.\n";
const PREVIOUS_UNREADABLE =
  "This automation's earlier runs couldn't be read for this run. Say so in your " +
  "reply, and don't report anything as new that an earlier run may already have " +
  "reported.\n";
const PREVIOUS_NONE_SUCCEEDED =
  "None of this automation's earlier runs finished its check, so treat everything you " +
  "find as not yet reported.\n";
const PREVIOUS_HEAD = "This automation's previous run started ";
// Items earlier runs finished are named under the previous run; older briefs lack them.
const PREVIOUS_HANDLED_HEAD =
  "Items its earlier runs finished, which are not new: skip them, closed or answered ones " +
  "included, and don't list them again:\n";
// Items the previous run listed that never got a task; older briefs lack them.
const PREVIOUS_UNREPORTED_HEAD =
  "It also listed these, but none of them got a task, so they aren't reported yet; " +
  "list each again if it still needs your owner:\n";
const PREVIOUS_TAIL =
  "What it reported is already reported: don't report it again as new. Report only " +
  "what changed since it started, or what it couldn't check.\n";
// Briefs from a short-lived earlier build waited about 30 seconds instead.
const TOOL_SEARCH_LINE_FIRST = TOOL_SEARCH_LINE.replace(
  "up to two minutes in all",
  "about 30 seconds in all",
);
const TRIGGER_SCOPE =
  "If this check finds one or more separate items, don't handle them here: list each on its own line,\n" +
  "  MATCH: <the item's id or link and a short summary>\n" +
  "and end there. Each item then runs on its own. Otherwise:\n";
// Briefs stored before a single item was listed as a MATCH line too.
const TRIGGER_SCOPE_BEFORE_SINGLE_ITEM =
  "If this check finds more than one separate item, don't handle them here: list each on its own line,\n" +
  "  MATCH: <the item's id or link and a short summary>\n" +
  "and end there. Each item then runs on its own. Otherwise:\n";
const MATCH_SCOPE_HEAD =
  "An earlier check of this automation found one or more items; this run handles only this one:\n  ";
// Match runs stored before a single item was listed said "several".
const MATCH_SCOPE_HEAD_BEFORE_ONE =
  "An earlier check of this automation found several items; this run handles only this one:\n  ";
const MATCH_SCOPE_TAIL = "\nDon't check for other items, and don't list items with MATCH lines.\n";
const BRIEF_TASK_LINE =
  "The server files the task on your board for you; don't file it yourself.\n";
const NOT_CHECKED_LINES =
  "- If you couldn't do the check at all (its service or tools were still unreachable after the wait), one line instead, and no task:\n" +
  "  NOT CHECKED: <which service, and what failed>\n" +
  "In journal notes and these lines, say what you did or found, not that a session started.\n";
const SAME_TITLE_SENTENCE =
  "Without a THREAD line, a task with the same title as this automation's open one " +
  "is added to that one.";
// Runs stored before they named the items they finished lack these lines.
const HANDLED_LINES =
  "If this check went through items that can come up again (a pull request, a ticket, a " +
  "message), name each one it finished on a line of its own, closed or answered ones " +
  "included, with its link:\n" +
  "  HANDLED: <its link>\n" +
  "Later runs skip the items named this way.\n";
const BRIEF_CLOSE =
  "Finish your final reply with exactly one of these:\n" +
  "- If it was quick and nothing needs tracking (a question answered, an alert that resolved itself, a change approved as is), one line:\n" +
  "  OUTCOME: <what you did, in one short sentence>\n" +
  "- If it needs follow-up work that should be tracked, a task title line, then a short description on the lines after it:\n" +
  "  TASK: <short task title>\n" +
  "  PRIORITY: <urgent, high, medium or low>, a line to add only when what it found makes the level obvious, such as an outage\n" +
  "  <what needs doing and where it stands>\n" +
  BRIEF_TASK_LINE +
  NOT_CHECKED_LINES +
  HANDLED_LINES +
  "If what you handled belongs to something that can come up again (an incident, a thread, an issue or a pull request), name it on a line before the OUTCOME or TASK line:\n" +
  "  THREAD: <its id or link>\n" +
  "A repeat of it is then added to the open task instead of making a new one. " +
  SAME_TITLE_SENTENCE +
  "\n</omni-agent-automation>";

// Runs stored before a same-titled task was added to the open one end with this.
const BRIEF_CLOSE_BEFORE_SAME_TITLE = BRIEF_CLOSE.replace(` ${SAME_TITLE_SENTENCE}`, "");

// Runs stored before the brief named a thread still end with this.
const BRIEF_CLOSE_BEFORE_THREAD =
  BRIEF_CLOSE.slice(0, BRIEF_CLOSE.indexOf(NOT_CHECKED_LINES) + NOT_CHECKED_LINES.length) +
  "</omni-agent-automation>";

// Runs stored before the brief asked for a NOT CHECKED line end with each close without it.
const BRIEF_CLOSES = [BRIEF_CLOSE, BRIEF_CLOSE_BEFORE_SAME_TITLE, BRIEF_CLOSE_BEFORE_THREAD]
  .flatMap((close) =>
    close.includes(HANDLED_LINES) ? [close, close.replace(HANDLED_LINES, "")] : [close],
  )
  .flatMap((close) =>
    close.includes(NOT_CHECKED_LINES) ? [close, close.replace(NOT_CHECKED_LINES, "")] : [close],
  );

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// The whole brief must end the message; a lookalike block with any other line stays visible.
const AGENT_RUN_BRIEF_RE = new RegExp(
  `${escapeRegExp(BRIEF_OPEN)}[^\\n]+${escapeRegExp(BRIEF_INTRO_TAIL)}` +
    `(?:${escapeRegExp(READ_ONLY_LINE)})?(?:${escapeRegExp(ACT_ONLY_WHEN_ASKED_LINE)})?(?:${escapeRegExp(TOOL_SEARCH_LINE)}|${escapeRegExp(TOOL_SEARCH_LINE_FIRST)})?` +
    `(?:${escapeRegExp(PREVIOUS_FIRST_RUN)}|${escapeRegExp(PREVIOUS_UNREADABLE)}|${escapeRegExp(PREVIOUS_NONE_SUCCEEDED)}|${escapeRegExp(PREVIOUS_HEAD)}[^\\n]+\\n(?:  > [^\\n]*\\n)*(?:${escapeRegExp(PREVIOUS_HANDLED_HEAD)}(?:  - [^\\n]*\\n)+)?${escapeRegExp(PREVIOUS_TAIL)}(?:${escapeRegExp(PREVIOUS_UNREPORTED_HEAD)}(?:  - [^\\n]*\\n)+)?)?` +
    `(?:${escapeRegExp(SWEEP_LINE)}|${escapeRegExp(SWEEP_LINE_BEFORE_MAIL)}|${escapeRegExp(SWEEP_LINE_BEFORE_LISTING)})?` +
    `(?:${escapeRegExp(COULD_NOT_LINE)})?` +
    `(?:${escapeRegExp(TRIGGER_SCOPE)}|${escapeRegExp(TRIGGER_SCOPE_BEFORE_SINGLE_ITEM)}|${escapeRegExp(MATCH_SCOPE_HEAD)}[^\\n]+${escapeRegExp(MATCH_SCOPE_TAIL)}|${escapeRegExp(MATCH_SCOPE_HEAD_BEFORE_ONE)}[^\\n]+${escapeRegExp(MATCH_SCOPE_TAIL)}|)` +
    `(?:${BRIEF_CLOSES.map(escapeRegExp).join("|")})$`,
);

/** Hide the canonical agent-run brief at the end of a user message; other text stays visible. */
export function stripAgentRunBrief(text: string): string {
  const trimmed = text.trimEnd();
  const found = AGENT_RUN_BRIEF_RE.exec(trimmed);
  return found ? trimmed.slice(0, found.index) : text;
}

/** A Python ``repr`` of a str, as the brief quotes the automation's name, read back. */
function unquotePythonRepr(quoted: string): string {
  const quote = quoted[0];
  if ((quote !== "'" && quote !== '"') || quoted.length < 2 || !quoted.endsWith(quote)) {
    return quoted;
  }
  return quoted.slice(1, -1).replace(/\\(.)/g, (escape, char: string) => {
    if (char === "\\" || char === "'" || char === '"') return char;
    if (char === "n" || char === "t") return " ";
    return escape;
  });
}

/**
 * The automation's name when ``text`` (after the run-context note is removed) ends with
 * the agent-run brief, or ``null`` when it carries none, which tells an agent's run from a
 * person's message.
 */
export function agentRunAutomationName(text: string): string | null {
  const trimmed = text.trimEnd();
  const found = AGENT_RUN_BRIEF_RE.exec(trimmed);
  if (!found) return null;
  const intro = found[0].slice(BRIEF_OPEN.length);
  // The name sits on one line that ends with the intro's tail, which the regex checked.
  const quoted = intro.slice(0, intro.indexOf("\n") + 1 - BRIEF_INTRO_TAIL.length);
  return unquotePythonRepr(quoted).trim();
}

const TRAILER_OUTCOME_RE = /^\s*OUTCOME:\s*(.+?)\s*$/i;
const TRAILER_TASK_RE = /^\s*TASK:\s*(.+?)\s*$/i;
const TRAILER_MATCH_RE = /^\s*MATCH:\s*(.+?)\s*$/i;
// Item and thread records the server reads from the reply's closing block.
const TRAILER_RECORD_RE = /^\s*(?:HANDLED|THREAD):\s*\S/i;

function lastLineIndex(lines: string[], pattern: RegExp): number {
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    if (pattern.test(lines[index]!)) return index;
  }
  return -1;
}

/** How many lines are left once blank and HANDLED/THREAD lines that end them are dropped. */
function endBeforeRecords(lines: string[]): number {
  let end = lines.length;
  while (end > 0 && (lines[end - 1]!.trim() === "" || TRAILER_RECORD_RE.test(lines[end - 1]!))) {
    end -= 1;
  }
  return end;
}

/**
 * A run's reply without the machine trailer the agent brief asked for. Mirrors
 * parse_outcome: the later of a TASK or OUTCOME line wins; a TASK trailer runs to the end,
 * and trailing MATCH, HANDLED and THREAD lines are dropped. A HANDLED line within the
 * answer stays. If nothing is left, the outcome sentence (or "Made a task: …") stands in.
 */
export function stripAgentRunTrailer(reply: string): string {
  const all = reply.split("\n");
  let lines = all.slice(0, endBeforeRecords(all));
  let dropped = lines.length < all.length;
  const task = lastLineIndex(lines, TRAILER_TASK_RE);
  // The brief asks for OUTCOME as the reply's last line; an earlier one is the agent's prose.
  const lastOutcome = lastLineIndex(lines, TRAILER_OUTCOME_RE);
  const outcome =
    lastOutcome >= 0 && lines.slice(lastOutcome + 1).every((line) => line.trim() === "")
      ? lastOutcome
      : -1;
  let taskTitle: string | null = null;
  let outcomeSentence: string | null = null;
  if (task >= 0 && task > outcome) {
    taskTitle = TRAILER_TASK_RE.exec(lines[task]!)![1]!;
    lines = lines.slice(0, task);
  } else if (outcome >= 0) {
    outcomeSentence = TRAILER_OUTCOME_RE.exec(lines[outcome]!)![1]!;
    lines.splice(outcome, 1);
  }
  const matches: string[] = [];
  let end = lines.length;
  while (
    end > 0 &&
    (lines[end - 1]!.trim() === "" ||
      TRAILER_MATCH_RE.test(lines[end - 1]!) ||
      TRAILER_RECORD_RE.test(lines[end - 1]!))
  ) {
    const match = TRAILER_MATCH_RE.exec(lines[end - 1]!);
    if (match) matches.unshift(match[1]!);
    else if (lines[end - 1]!.trim() !== "") dropped = true;
    end -= 1;
  }
  const kept = (matches.length > 0 || dropped ? lines.slice(0, end) : lines).join("\n").trimEnd();
  if (kept !== "") return kept;
  if (taskTitle !== null) return `Made a task: ${taskTitle}`;
  if (outcomeSentence !== null) return outcomeSentence;
  if (matches.length > 0) return matches.join("\n");
  // A reply of nothing but records keeps them, rather than showing nothing.
  return reply;
}
