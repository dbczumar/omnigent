// Ticket labels as people read and change them. The server stays the judge of who
// may add or remove a sign-off, `kind` or `risk`; these helpers only shape the write.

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
/**
 * Bookkeeping labels an agent's board keeps on its tasks. Cards hide them; the ticket
 * panel still lists them.
 */
export const AGENT_BOOKKEEPING_LABELS: ReadonlySet<string> = new Set([
  "omni-task",
  "omni-task-notice",
  HANDED_TO_LABEL,
  "omni-via-thread",
  "omni-via-chat",
  "omni-asked-by",
  VIA_SLACK_LABEL,
  SLACK_THREAD_LABEL,
  STUCK_LABEL,
  BUDGET_LABEL,
]);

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

/**
 * An ask's question as the viewer reads it: a leading @mention addressing them is dropped and
 * any other mention of them reads "you", so "@ada@example.com Which color?" is "Which color?".
 * Pass ``address: false`` for text that may not address anyone, such as a status line, so a
 * leading mention stays its subject ("you approved the plan"). Code is left as written.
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
  const leading = new RegExp(`^\\s*${mention}(?!\\s*,?\\s*(?:(?:and|or)\\b|&|@))[,:]?\\s*`, "i");
  const startsWithViewer = new RegExp(`^\\s*${mention}`, "i");
  const anywhere = new RegExp(mention, "gi");
  const parts = question.split(/(```[\s\S]*?```|`[^`\n]*`)/);
  const first = parts[0]!;
  const addressed = address && leading.test(first);
  const capitalize = startsWithViewer.test(first);
  if (addressed) parts[0] = first.replace(leading, "");
  const text = parts
    .map((part, index) => (index % 2 ? part : part.replace(anywhere, "you")))
    .join("");
  if (!text.trim()) return question;
  return capitalize ? text.replace(/^\s*/, "").replace(/^./, (c) => c.toUpperCase()) : text;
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
