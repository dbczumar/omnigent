// Ticket labels as people read and change them. The server stays the judge of who
// may add or remove a sign-off, `kind` or `risk`; these helpers only shape the write.

import { markdownPreviewText } from "@/lib/markdownPreviewText";
import { ABBREVIATION_END } from "@/lib/sentences";
import {
  LEAD_IDENTITY_ID,
  TICKET_LABELS_MAX,
  type FactoryWorkRules,
  type ProjectIdentity,
  type TicketEdit,
  type TicketLabel,
} from "@/lib/factoryApi";

export const ASSIGNEE_LABEL = "assignee";
/** On an Omni Agent's board, the person a ticket escalates to, by email. */
export const ESCALATES_TO_LABEL = "escalates-to";
export const APPROVED_LABEL = "approved";
export const NEEDS_HUMAN_LABEL = "needs-human";
/** A task's optional target date, as an ISO day (`2027-01-08`); New task writes it. */
export const TARGET_DATE_LABEL = "target-date";
/** The agent a task was handed to; its value is the agent's name. */
export const HANDED_TO_LABEL = "omni-via";
export const WAITING_LABEL = "waiting";
/** The agent's spend-limit notice: a system item for its owner and Managers, never a person's. */
export const BUDGET_LABEL = "omni-budget";
/** Set on a task filed by tagging its agent in Slack. */
export const VIA_SLACK_LABEL = "omni-via-slack";
/** The Slack thread a tagged task came from, as its permalink. */
export const SLACK_THREAD_LABEL = "omni-slack-thread";
/** Set by older servers while a task was stalled; its value is why. Cards hide it. */
export const STUCK_LABEL = "stuck";
/** On a task realized through a project: the project's id. */
export const TASK_PROJECT_LABEL = "project";
/** On a sub-task moved to a task's project, the id of the agent-board sub-task it replaces. */
export const MOVED_FROM_LABEL = "moved-from";
/** On that agent-board sub-task, the id of its moved copy. */
export const MOVED_TO_LABEL = "moved-to";
/** Where a task came from, recorded when it was filed; its detail shows it as a Source row. */
export const TASK_SOURCE_LABEL = "task-source";
export const TASK_SOURCE_META_LABEL = "task-source-meta";
export const TASK_SOURCE_URL_LABEL = "task-source-url";
export const TASK_SOURCE_QUOTE_LABEL = "task-source-quote";
export const TASK_SOURCE_LABELS: ReadonlySet<string> = new Set([
  TASK_SOURCE_LABEL,
  TASK_SOURCE_META_LABEL,
  TASK_SOURCE_URL_LABEL,
  TASK_SOURCE_QUOTE_LABEL,
]);
/**
 * Bookkeeping labels an agent's board keeps on its tasks: routing and watch state the server
 * reads back, keyed by ids, that say nothing a person acts on. Cards and the ticket panel hide
 * them; the label editor still edits them. Person-facing labels, such as `category` and `needs-human`, aren't here.
 */
export const AGENT_BOOKKEEPING_LABELS: ReadonlySet<string> = new Set([
  "omni-task",
  "omni-task-notice",
  HANDED_TO_LABEL,
  "omni-via-thread",
  "omni-via-chat",
  "omni-via-task",
  "omni-asked-by",
  "omni-hand-off-ref",
  "stuck-via",
  "stuck-urgent",
  "cancelled-with",
  VIA_SLACK_LABEL,
  SLACK_THREAD_LABEL,
  STUCK_LABEL,
  BUDGET_LABEL,
  MOVED_FROM_LABEL,
  MOVED_TO_LABEL,
  ...TASK_SOURCE_LABELS,
]);

/** The server's hold on Done until the app runs a merge: "… of owner/repo@sha (#817)". */
const DEPLOY_WAIT = /^on a deployed check of [\w.-]+\/[\w.-]+@([0-9a-f]{7,40})(?: \(#(\d+)\))?$/i;

/**
 * A deploy wait as a person reads it, by the pull request the ticket lists rather than the
 * commit the server checks; a wait that doesn't name its pull request falls back to the short
 * commit.
 * Null for any other wait.
 */
export function deployWaitText(value: string): string | null {
  const match = DEPLOY_WAIT.exec(value.trim());
  if (!match) return null;
  return match[2]
    ? `Waiting for the deploy that includes #${match[2]}`
    : `Waiting for the deploy of ${match[1].slice(0, 7)}`;
}

/** The recorded wait label, when it contains visible text. */
export function recordedTicketWait(labels: readonly TicketLabel[]): string | null {
  const value = labels.find((label) => label.key === WAITING_LABEL)?.value;
  return value?.trim() ? value : null;
}

/** What a generic recorded wait reads after: "on T-55" follows "Waiting ", anything else "Waiting: ". */
export function recordedWaitLead(value: string): string {
  return /^(?:on|for|until)\b/i.test(value.trim()) ? "Waiting " : "Waiting: ";
}

/**
 * A `waiting` label's value as the wait it records, the one wording every surface shows:
 * a deploy wait reads by its pull request, and "on T-55" reads "Waiting on T-55".
 */
export function recordedWaitText(value: string): string {
  return deployWaitText(value) ?? `${recordedWaitLead(value)}${value.trim()}`;
}

/** Whether the task was filed from Slack, and its thread's link when that's a safe web link. */
export function slackSource(labels: readonly TicketLabel[]): { threadUrl: string | null } | null {
  const live = labels.filter((label) => !label.removed);
  if (!live.some((label) => label.key === VIA_SLACK_LABEL)) return null;
  const thread = live.find((label) => label.key === SLACK_THREAD_LABEL)?.value?.trim() ?? "";
  return { threadUrl: /^https:\/\//i.test(thread) ? thread : null };
}
/** Prefix of a requester outside the project, such as an imported pull request's author. */
const OUTSIDE_REQUESTER_PREFIX = "github:";
const PROJECT_REQUESTER_PREFIX = "project:";
/** How labels name the Lead's stored id; the identities API calls it `orchestrator`. */
const STORED_LEAD_ID = "00000000000000000000000000000001";

/** A role id as the identities API shows it, so labels and roles compare and color alike. */
export function apiRoleId(identityId: string): string {
  return identityId === STORED_LEAD_ID ? LEAD_IDENTITY_ID : identityId;
}

/** The ticket's assignee label, or null when it has none. */
export function ticketAssignee(labels: readonly TicketLabel[]): TicketLabel | null {
  return labels.find((label) => label.key === ASSIGNEE_LABEL && label.value?.trim()) ?? null;
}

/** Whether *role* is the one an assignee label names, by id or by its shown name. */
export function assigneeIsRole(assignee: TicketLabel, role: ProjectIdentity): boolean {
  if (assignee.removed) return false;
  if (assignee.identity_id) return apiRoleId(assignee.identity_id) === role.id;
  return assignee.value.trim().toLowerCase() === role.name.trim().toLowerCase();
}

/** The role that takes unassigned tickets: the router the owner chose, else the Lead. */
export function defaultAssigneeRoleId(routerIdentityId: string | null | undefined): string {
  return routerIdentityId ?? LEAD_IDENTITY_ID;
}

/** The write that assigns *roleId*, or with null clears the assignee. */
export function assigneeEdit(roleId: string | null): TicketEdit {
  return roleId === null
    ? { remove_labels: [ASSIGNEE_LABEL] }
    : { add_labels: [{ key: ASSIGNEE_LABEL, value: roleId }] };
}

/** Why a label can't be added as typed, or null when the server may take it. */
export function labelProblem(labels: readonly TicketLabel[], key: string): string | null {
  const trimmed = key.trim();
  if (!trimmed) return "Enter a label name";
  if (labels.length >= TICKET_LABELS_MAX && !labels.some((label) => label.key === trimmed)) {
    return `A ticket holds at most ${TICKET_LABELS_MAX} labels`;
  }
  return null;
}

/** The write that adds or replaces one label; the server applies it to the labels as they are. */
export function labelAddEdit(key: string, value: string): TicketEdit {
  return { add_labels: [{ key: key.trim(), value: value.trim() }] };
}

export function labelRemoveEdit(key: string): TicketEdit {
  return { remove_labels: [key] };
}

const COMMIT_SHA = /^[0-9a-f]{40}$/;

/** Whether a label's value is a commit, which reads in its short form. */
export function isCommitSha(value: string): boolean {
  return COMMIT_SHA.test(value);
}

/** A kind label showing its name from the work rules; an id the rules lack keeps its value. */
export function labelWithKindName(
  label: TicketLabel,
  kinds: FactoryWorkRules["kinds"] | undefined,
): TicketLabel {
  if (label.key !== "kind") return label;
  const kind = kinds?.find((item) => item.id === label.value);
  return kind ? { ...label, value: kind.name } : label;
}

/** A label as it reads: "kind: fix", a commit as its short SHA, a bare key alone. */
export function labelText(label: TicketLabel): string {
  if (!label.value) return label.key;
  return `${label.key}: ${isCommitSha(label.value) ? label.value.slice(0, 7) : label.value}`;
}

/** The approved sign-off in plain words: "Approved at 3b43db9" for the commit it names. */
export function approvedText(label: TicketLabel): string {
  if (!label.value) return "Approved";
  return isCommitSha(label.value)
    ? `Approved at ${label.value.slice(0, 7)}`
    : `Approved: ${label.value}`;
}

/** Chips in reading order: who it needs and who has it first, then the rest as stored. */
export function orderedLabels(labels: readonly TicketLabel[]): TicketLabel[] {
  const rank = (label: TicketLabel) =>
    label.key === NEEDS_HUMAN_LABEL ? 0 : label.key === ASSIGNEE_LABEL ? 1 : 2;
  return [...labels].sort((left, right) => rank(left) - rank(right));
}

/** A person's name from their id: "ann.lee@example.com" reads "Ann Lee". */
export function personName(userId: string): string {
  if (userId.startsWith(OUTSIDE_REQUESTER_PREFIX)) {
    return `GitHub: ${userId.slice(OUTSIDE_REQUESTER_PREFIX.length)}`;
  }
  if (userId.startsWith(PROJECT_REQUESTER_PREFIX)) return userId;
  const local = userId.split("@", 1)[0] || userId;
  const words = local.split(/[._+-]+/).filter(Boolean);
  if (words.length === 0) return userId;
  return words.map((word) => word[0].toUpperCase() + word.slice(1)).join(" ");
}

/** "you" for the viewer, else the person's name. */
export function personLabel(userId: string, viewerId: string | null): string {
  return viewerId !== null && userId === viewerId ? "you" : personName(userId);
}

/**
 * An ask split into its question and the context the asking guidance adds after it,
 * "Waiting: … Meanwhile: …", so a card can show the question alone and the context
 * muted. Context is null when the ask has none, or nothing but context.
 */
export function splitAskContext(text: string): { question: string; context: string | null } {
  // A label inside code (an odd number of backticks before it) is part of the question.
  const match = [...text.matchAll(/(?:^|\s)(?=(?:Waiting|Meanwhile):\s)/g)].find(
    (found) => (text.slice(0, found.index).match(/`/g)?.length ?? 0) % 2 === 0,
  );
  if (!match || match.index === 0) return { question: text, context: null };
  const question = text.slice(0, match.index).trim();
  const context = text.slice(match.index).trim();
  return question ? { question, context } : { question: text, context: null };
}

// A list item's marker: a bullet, or a number and its period or parenthesis.
const LIST_MARKER = "(?:[-*+]|\\d{1,9}[.)])";
const LIST_ITEM_START = new RegExp(`${LIST_MARKER}[ \\t]+$`);

/**
 * An ask's question as the viewer reads it. A mention of the viewer is an address, and is
 * dropped, when it leads the text ("@ada@example.com Which color?" is "Which color?"), or when it
 * begins a sentence, line or list item and is followed by a comma, a colon, or a capitalized word
 * ("Nothing pushed. @ada@example.com Approve?" is "Nothing pushed. Approve?"). Any other mention
 * of the viewer is their subject: "You" at the start of a sentence or line, "you" mid-sentence
 * ("CI failed. @ada@example.com reverted it." is "CI failed. You reverted it."). A period after
 * an abbreviation, as in "e.g. @ada@example.com", doesn't start a sentence. Pass ``address:
 * false`` for text that may not address anyone, such as a status line, so a leading mention
 * stays its subject ("you approved the plan"). Code is left as written.
 */
export function questionForViewer(
  question: string,
  viewerId: string | null,
  { address = true }: { address?: boolean } = {},
): string {
  if (!viewerId) return question;
  const escaped = viewerId.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  // The mention ends where the email does; a sentence's closing period isn't part of it.
  const mention = `@${escaped}(?![\\w-]|\\.\\w)`;
  // Not an address when more people follow, as in "@ada and @bob, which color?".
  const notMore = "(?!\\s*,?\\s*(?:(?:and|or)\\b|&|@))";
  // At the text's start, a word after the mention makes it an address ("@ada which?"), but
  // punctuation after it, as in "@ada (design)", doesn't.
  const leadingAddress = new RegExp(`^${notMore}(?:[,:]\\s*|\\s+(?=\\w)|$)`);
  // Mid-text, only a comma, a colon, or a capitalized word after the mention addresses the
  // viewer; "CI failed. @ada@example.com reverted it." keeps the mention as its subject.
  const midAddress = new RegExp(`^${notMore}(?:[,:]\\s*|\\s+(?=[A-Z]))`);
  // A code span is matched only to be skipped, so a mention inside it is never touched.
  const token = new RegExp(
    `(\`\`\`[\\s\\S]*?\`\`\`|\`[^\`\\n]*\`)|((?:^|\\n)[ \\t]*${LIST_MARKER}[ \\t]+|^\\s*|[.!?]\\s+|\\n\\s*)?${mention}`,
    "gi",
  );
  let out = "";
  let cursor = 0;
  let capitalizeNext = false;
  const emit = (text: string) => {
    if (!text) return;
    out += capitalizeNext ? text[0]!.toUpperCase() + text.slice(1) : text;
    capitalizeNext = false;
  };
  for (const match of question.matchAll(token)) {
    const [whole, code, boundary] = match;
    if (code !== undefined) continue;
    const offset = match.index!;
    // Text start, a sentence end, or a line start: the mention begins a sentence. A period
    // after an abbreviation ends no sentence.
    const endsSentence =
      boundary !== undefined &&
      !(
        boundary.startsWith(".") &&
        ABBREVIATION_END.test(question.slice(Math.max(0, offset - 4), offset + 1))
      );
    const starts = offset === 0 || endsSentence;
    // A list item reads as text mid-way does, and its marker stays, even at the text's start.
    const listed = boundary !== undefined && LIST_ITEM_START.test(boundary);
    const keepBoundary = offset > 0 || listed;
    const rest = question.slice(offset + whole.length);
    const found =
      address && starts ? (offset === 0 && !listed ? leadingAddress : midAddress).exec(rest) : null;
    // An address that is all its list item says stays, as its subject, so no bullet is left empty.
    const emptiesItem =
      found !== null &&
      (found[0].includes("\n") || !rest.slice(found[0].length).split("\n", 1)[0]!.trim());
    const tail = listed && emptiesItem ? null : found;
    emit(question.slice(cursor, offset));
    if (tail) {
      // The address is dropped with its punctuation; the sentence before it keeps its boundary.
      if (keepBoundary) out += boundary ?? "";
      capitalizeNext = true;
      cursor = offset + whole.length + tail[0].length;
    } else {
      if (keepBoundary) out += boundary ?? "";
      out += starts ? "You" : "you";
      capitalizeNext = false;
      cursor = offset + whole.length;
    }
  }
  emit(question.slice(cursor));
  return out.trim() ? out : question;
}

// The server's brief for a waiting task: "Question: …" or "Question on “Title”: …".
const QUESTION_BRIEF =
  /^(Question(?: on (?:“[^\n]*?”|a (?:sub-task|milestone) on another board))?: )/;

/**
 * A task's brief as the viewer reads it. A question brief keeps its prefix and reads the
 * question after it as addressed to them: "Question: @ada@example.com Which?" is
 * "Question: Which?". Any other brief is read as ``questionForViewer`` reads it.
 */
export function briefForViewer(
  brief: string,
  viewerId: string | null,
  options: { address?: boolean } = {},
): string {
  const prefix = QUESTION_BRIEF.exec(brief)?.[1];
  if (!prefix) return questionForViewer(brief, viewerId, options);
  return prefix + questionForViewer(brief.slice(prefix.length), viewerId);
}

/** The server keeps at most this many code points of a task's latest update. */
export const LATEST_UPDATE_MAX_CHARS = 300;

/** Whether the server may have cut *latestUpdate*, as stored, at its length cap. */
export function latestUpdateMayBeCut(latestUpdate: string): boolean {
  return Array.from(latestUpdate).length >= LATEST_UPDATE_MAX_CHARS;
}

// A link or image the server's length cap cut off: in its label, its address or its title.
// A label may hold a whole image, as a badge's link does.
const CUT_OFF_LINK =
  /(!?)\[((?:!\[[^\]\n]*\]\([^)\s]*\)|[^\]\n])*)(?:\]\([^)\s]*(?:[ \t]+"[^"\n]*)?)?$/;
// A run of backticks, which opens or closes code.
const BACKTICKS = /`+/g;
// What comes before a fence's backticks on its line.
const FENCE_INDENT = /(?:^|\n) {0,3}$/;
// A bare URL or path, after a space or the text's start: its characters stay as written, so
// "https://example.com/_a_/b" and "src/__init__.py" keep their underscores.
const BARE_ADDRESS =
  /(^|\s)((?:https?:\/\/|(?:[A-Za-z0-9.-][\w.-]*)?\/)[^\s<>[\]()`~|]*[^\s<>[\]()`~|.,;:!?'"*_])/g;
// An autolink, `<https://…>`, shows its address as written.
const AUTOLINK = /<((?:https?|mailto):[^\s<>]+)>/g;
// The private-use characters the Markdown reading keeps its places with.
const MARKS = new RegExp(`[${String.fromCharCode(0xe000)}${String.fromCharCode(0xe001)}]`, "g");
// A bare address waits behind one while the Markdown is read. A private-use character.
const ADDRESS_MARK = String.fromCharCode(0xe001);
const ADDRESS_PLACEHOLDER = new RegExp(`${ADDRESS_MARK}(\\d+)${ADDRESS_MARK}`, "g");

function backtickRuns(text: string): number {
  return text.match(BACKTICKS)?.length ?? 0;
}

/** *brief* with a link or code the length cap cut off at its end made whole. */
function closeCutOff(brief: string): string {
  let text = brief;
  // A label can end in a cut-off image of its own, which the next pass leaves out.
  for (let pass = 0; pass < 3; pass += 1) {
    const cut = CUT_OFF_LINK.exec(text);
    // A link inside code is code.
    if (!cut || backtickRuns(text.slice(0, cut.index)) % 2 === 1) break;
    text = text.slice(0, cut.index) + (cut[1] ? "" : cut[2]);
  }
  // Inline code cut off before its closing backticks still reads as code. A cut-off fence
  // already does.
  const runs = [...text.matchAll(BACKTICKS)];
  const last = runs.at(-1);
  const fence =
    last !== undefined && last[0].length >= 3 && FENCE_INDENT.test(text.slice(0, last.index));
  if (runs.length % 2 === 1 && last && !fence) text += last[0];
  return text;
}

/**
 * A task's brief, as ``briefForViewer`` gives it, as one line of plain words for the gray
 * update line on a task and a Tasks row's hover. An agent writes its updates in Markdown: a
 * link shows as its label, an image is left out, code and emphasis keep their text, and list
 * items and lines join as ``markdownPreviewText`` joins blocks, after " · " when the one before
 * ends without punctuation. A bare URL, path or autolink stays as written. With ``cut``, for a
 * brief the server may have cut at its length cap (see ``latestUpdateMayBeCut``), a link or
 * code cut off at the end reads as if whole.
 *
 * @example plainBrief("Wrote it. [notes.md](/v1/projects/p/files/f/content)\n- one\n- two")
 *   is "Wrote it. notes.md · one · two".
 */
export function plainBrief(brief: string, { cut = false }: { cut?: boolean } = {}): string {
  const addresses: string[] = [];
  const keep = (address: string) => {
    addresses.push(address);
    return `${ADDRESS_MARK}${addresses.length - 1}${ADDRESS_MARK}`;
  };
  const unmarked = brief.replace(MARKS, "");
  const marked = (cut ? closeCutOff(unmarked) : unmarked)
    .replace(AUTOLINK, (_link, address: string) => keep(address))
    .replace(BARE_ADDRESS, (_match, before: string, address: string) => before + keep(address));
  return markdownPreviewText(marked, { images: "drop" }).replace(
    ADDRESS_PLACEHOLDER,
    (_placeholder, index: string) => addresses[Number(index)]!,
  );
}
