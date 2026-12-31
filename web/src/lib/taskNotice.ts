// The one-time notice an Omni Agent's thread shows on a person's first task: the
// agent's Managers can see every task it works on. The server records it as a
// `resource_event` transcript item and publishes it live; this module reads it back.

/** The `event_type` the server stamps on the notice's transcript item. */
export const TASK_VISIBILITY_NOTICE_EVENT_TYPE = "omni.task.visibility_notice";

/** The `event_type` of the line saying how a task the chat recorded ended. */
export const TASK_OUTCOME_EVENT_TYPE = "omni.task.outcome_notice";

/** The `event_type` of the notice that an automation stopped on the model's budget. */
export const BUDGET_STOP_NOTICE_EVENT_TYPE = "omni.agent.budget_stop_notice";

/** The `event_type` of a progress card for a task the chat recorded. */
export const TASK_PROGRESS_EVENT_TYPE = "omni.task.progress_update";

/** The `event_type` of the line shown the moment the chat's agent starts recording a task. */
export const TASK_RECORDING_EVENT_TYPE = "omni.task.recording_notice";

/** The `event_type` marking a recording line's record call finished. */
export const TASK_RECORDING_SETTLED_EVENT_TYPE = "omni.task.recording_settled";

const NOTICE_EVENT_TYPES: readonly unknown[] = [
  TASK_VISIBILITY_NOTICE_EVENT_TYPE,
  TASK_OUTCOME_EVENT_TYPE,
  BUDGET_STOP_NOTICE_EVENT_TYPE,
  TASK_PROGRESS_EVENT_TYPE,
  TASK_RECORDING_EVENT_TYPE,
];

/** A recording line, or the item that settles one, keyed by the line's id. */
export interface TaskRecording {
  id: string;
  /** Set on the settling item, which renders nothing itself. */
  settles?: true;
  /** On the settling item: the task the call filed, or null when it filed none. */
  ticketId?: string | null;
  /** On a hand-off's line: its task's New card shows below the reply announcing it. */
  handOff?: true;
}

/** The question a Waiting card shows: an open ask on the task or one of its sub-tasks. */
export interface TaskProgressAsk {
  /** Tells one question apart from a later one on the same ticket. */
  key: string;
  /** The asking ticket, which the answer is written to. */
  ticketId: string;
  projectId: string;
  title: string;
  reason: string;
  question: string | null;
  options: string[];
  needsHuman: string | null;
  /** Once answered: the reply that answered it, or null when it wasn't a reply. */
  answer?: string | null;
  /** Once answered: whether the chat's own person wrote the reply. */
  answeredByYou?: boolean;
}

const CARD_STATES = ["new", "progress", "done", "waiting", "answered", "retired"] as const;

const TASK_CARD_STATES = ["in_progress", "waiting", "stuck", "done"] as const;

export type TaskCardState = (typeof TASK_CARD_STATES)[number];

const isTaskCardState = (value: unknown): value is TaskCardState =>
  (TASK_CARD_STATES as readonly unknown[]).includes(value);

const isCardState = (value: unknown): value is (typeof CARD_STATES)[number] =>
  (CARD_STATES as readonly unknown[]).includes(value);

/** A task's progress card, as the server filled it in from the board. */
export interface TaskProgressCard {
  ticketId: string;
  number: number | null;
  title: string;
  state: (typeof CARD_STATES)[number];
  done: number;
  total: number;
  /** Sub-tasks finished since the task's last card. */
  finished: string[];
  /** A new task's planned sub-tasks. */
  planned: string[];
  /** The agent's short take, in markdown. */
  take: string;
  next: string | null;
  /** Questions waiting on the person. */
  questions: number;
  /** What happened since the chat's last card for the task, its first line. */
  change?: string;
  /** The task's own state, which its status shows; absent on a card from before it was kept. */
  taskState?: TaskCardState;
  /** A task chat's head: the task waits on the person now, so its status says so. */
  waitingOnYou?: boolean;
  /** A question's card's question: waiting, answered, or no longer needed. */
  ask?: TaskProgressAsk;
  /** The agent that did a handed-off task, on its Done card. */
  doer?: string;
  /** When the card was posted, in epoch seconds; null on a card from before it was kept. */
  postedAt: number | null;
}

/** A notice's text and, for a task's outcome line, how it ended and which task it names. */
export interface TaskNoticeFields {
  text: string;
  outcome?: string;
  ticketId?: string;
  /** The task's full result, in markdown, when the line shows only its first part. */
  detail?: string;
  /** The card that shows in place of the line. */
  card?: TaskProgressCard;
  recording?: TaskRecording;
  /** The task's Done again, in its agent's own final words. */
  rewrites?: true;
}

const strings = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((entry): entry is string => typeof entry === "string") : [];

/** A notice's progress card, or undefined when it has none or it's malformed. */
export function readTaskProgressCard(value: unknown): TaskProgressCard | undefined {
  if (!value || typeof value !== "object") return undefined;
  const card = value as Record<string, unknown>;
  const { ticket_id, title, state, done, total } = card;
  if (typeof ticket_id !== "string" || typeof title !== "string") return undefined;
  if (!isCardState(state)) return undefined;
  if (typeof done !== "number" || typeof total !== "number") return undefined;
  const ask = readAsk(card.ask);
  // A question's card is nothing without its question.
  if ((state === "waiting" || state === "answered" || state === "retired") && !ask)
    return undefined;
  return {
    ticketId: ticket_id,
    number: typeof card.number === "number" ? card.number : null,
    title,
    state,
    done,
    total,
    finished: strings(card.finished),
    planned: strings(card.planned),
    take: typeof card.take === "string" ? card.take : "",
    next: typeof card.next === "string" && card.next.trim() ? card.next : null,
    questions: typeof card.questions === "number" ? card.questions : 0,
    ...(typeof card.change === "string" && card.change.trim() ? { change: card.change } : {}),
    ...(isTaskCardState(card.task_state) ? { taskState: card.task_state } : {}),
    ...(ask ? { ask } : {}),
    ...(typeof card.doer === "string" && card.doer.trim() ? { doer: card.doer } : {}),
    postedAt: typeof card.posted_at === "number" ? card.posted_at : null,
  };
}

function readAsk(value: unknown): TaskProgressAsk | undefined {
  if (!value || typeof value !== "object") return undefined;
  const ask = value as Record<string, unknown>;
  const { key, ticket_id, project_id, title, reason } = ask;
  if (
    typeof key !== "string" ||
    typeof ticket_id !== "string" ||
    typeof project_id !== "string" ||
    typeof title !== "string" ||
    typeof reason !== "string"
  ) {
    return undefined;
  }
  return {
    key,
    ticketId: ticket_id,
    projectId: project_id,
    title,
    reason,
    question: typeof ask.question === "string" ? ask.question : null,
    options: strings(ask.options),
    needsHuman: typeof ask.needs_human === "string" ? ask.needs_human : null,
    ...("answer" in ask ? { answer: typeof ask.answer === "string" ? ask.answer : null } : {}),
    ...(ask.answered_by_you === true ? { answeredByYou: true } : {}),
  };
}

/** The notice's fields from a persisted or live notice item, or null for any other item. */
export function readTaskNotice(item: Record<string, unknown>): TaskNoticeFields | null {
  if (item.type !== "resource_event") return null;
  const resource = item.resource;
  if (!resource || typeof resource !== "object") return null;
  const recordingId = typeof item.resource_id === "string" ? item.resource_id : "";
  if (item.event_type === TASK_RECORDING_SETTLED_EVENT_TYPE) {
    if (!recordingId) return null;
    const ticket = (resource as Record<string, unknown>).ticket_id;
    return {
      text: "",
      recording: {
        id: recordingId,
        settles: true,
        ticketId: typeof ticket === "string" ? ticket : null,
      },
    };
  }
  if (!NOTICE_EVENT_TYPES.includes(item.event_type)) return null;
  const { text, outcome, detail, card, rewrites, hand_off } = resource as Record<string, unknown>;
  if (typeof text !== "string" || !text.trim()) return null;
  const notice: TaskNoticeFields = { text };
  if (item.event_type === TASK_RECORDING_EVENT_TYPE) {
    if (!recordingId) return null;
    notice.recording = hand_off === true ? { id: recordingId, handOff: true } : { id: recordingId };
    return notice;
  }
  const progress = readTaskProgressCard(card);
  if (progress) notice.card = progress;
  // Only an outcome line names a task whose later line can settle it.
  if (typeof outcome === "string") {
    notice.outcome = outcome;
    if (item.resource_type === "ticket" && typeof item.resource_id === "string") {
      notice.ticketId = item.resource_id;
    }
    if (typeof detail === "string" && detail.trim()) notice.detail = detail;
    if (outcome === "done" && rewrites === true) notice.rewrites = true;
  }
  return notice;
}

/** What a stuck line reads once the same task's paused line follows it. */
export const STUCK_PAUSED_RESOLUTION = "No longer stuck: paused by the spend limit.";

interface ResolvableNotice {
  kind: string;
  outcome?: string;
  ticketId?: string;
  resolved?: string;
}

/**
 * Mark each stuck line that a later paused line for the same task answers. The stuck
 * flag comes off when the limit is found to hold the task, so its line stays in place but
 * reads resolved. Returns the same array when nothing changes; changed entries are copies.
 */
export function resolveStuckNotices<T extends ResolvableNotice>(entries: T[]): T[] {
  const pausedLater = new Set<string>();
  let out: T[] | null = null;
  for (let i = entries.length - 1; i >= 0; i -= 1) {
    const entry = entries[i]!;
    if (entry.kind !== "task_notice" || !entry.ticketId) continue;
    if (entry.outcome === "paused") pausedLater.add(entry.ticketId);
    const resolved =
      entry.outcome === "stuck" && pausedLater.has(entry.ticketId)
        ? STUCK_PAUSED_RESOLUTION
        : undefined;
    // A paused line settles only the stuck line just before it, not one from an earlier flag.
    if (entry.outcome === "stuck") pausedLater.delete(entry.ticketId);
    if (entry.resolved === resolved) continue;
    out ??= entries.slice();
    out[i] = { ...entry, resolved };
  }
  return out ?? entries;
}

interface RewritableNotice {
  kind: string;
  outcome?: string;
  ticketId?: string;
  // Optional so non-notice bubbles pass through; only task notices are rewritten.
  text?: string;
  detail?: string;
  card?: TaskProgressCard;
  rewrites?: true;
  folded?: boolean;
}

/**
 * Show a task's Done in its agent's own final words, where the Done was first posted: the
 * agent's final update took the place of the server's copy of its result. The rewriting
 * line folds away; one whose Done isn't loaded shows as is. Run before
 * {@link foldAnsweredCards}, which reads the Done card in its place. Returns the same array
 * when nothing changes; changed entries are copies.
 */
export function foldRewrittenOutcomes<T extends RewritableNotice>(entries: T[]): T[] {
  const doneAt = new Map<string, number>();
  let out: T[] | null = null;
  entries.forEach((entry, index) => {
    if (entry.kind !== "task_notice" || entry.outcome !== "done" || !entry.ticketId) return;
    const at = doneAt.get(entry.ticketId);
    if (!entry.rewrites) {
      doneAt.set(entry.ticketId, index);
      return;
    }
    if (at === undefined) return;
    const head = (out ?? entries)[at]!;
    // The card keeps the time it was first posted, as an updated card does.
    const card =
      entry.card && head.card ? { ...entry.card, postedAt: head.card.postedAt } : entry.card;
    out ??= entries.slice();
    out[at] = { ...head, text: entry.text, detail: entry.detail, card: card ?? head.card };
    out[index] = { ...entry, folded: true };
  });
  return out ?? entries;
}

interface FoldableNotice {
  kind: string;
  card?: TaskProgressCard;
  folded?: boolean;
}

/**
 * Show each task's New card and each question's card once, where it was first posted, as
 * the latest item says: a New card the plan reached since, a question answered or no
 * longer needed. The later items fold away; a card whose first item isn't loaded shows as
 * is. Returns the same array when nothing changes; changed entries are copies.
 */
export function foldAnsweredCards<T extends FoldableNotice>(entries: T[]): T[] {
  const first = new Map<string, number>();
  // The ask keys each question card has folded in, so a settled item for any of them folds in.
  const folded = new Map<string, Set<string>>();
  let out: T[] | null = null;
  entries.forEach((entry, index) => {
    const card = entry.kind === "task_notice" ? entry.card : undefined;
    if (!card) return;
    if (card.state === "done" && !card.ask) {
      // A finished task's card stands for its New card, which folds away. A later New card
      // for the same task then starts a fresh one, as after a reopen.
      const newKey = `new:${card.ticketId}`;
      const newAt = first.get(newKey);
      if (newAt !== undefined) {
        const head = (out ?? entries)[newAt]!;
        if (!head.folded) (out ??= entries.slice())[newAt] = { ...head, folded: true };
        first.delete(newKey);
      }
      return;
    }
    if (card.ask) {
      // One card per asking ticket: a question put in its place while it waits updates the
      // card, and the answer or retirement of any question folded into it settles it there.
      const askKey = `ask:${card.ticketId}:${card.ask.ticketId}`;
      const at = first.get(askKey);
      const head = at === undefined ? undefined : (out ?? entries)[at]!;
      const askKeys = folded.get(askKey);
      if (card.state === "waiting") {
        if (head?.card?.state === "waiting" && askKeys) {
          if (head.card.ask?.key !== card.ask.key) {
            (out ??= entries.slice())[at!] = { ...head, card: { ...head.card, ask: card.ask } };
          }
          askKeys.add(card.ask.key);
          if (!entry.folded) (out ??= entries.slice())[index] = { ...entry, folded: true };
        } else {
          // The task's previous question is settled, so this one starts a fresh card.
          first.set(askKey, index);
          folded.set(askKey, new Set([card.ask.key]));
        }
        return;
      }
      if (head === undefined || askKeys === undefined) {
        first.set(askKey, index);
        folded.set(askKey, new Set([card.ask.key]));
        return;
      }
      // Another question's answer isn't this card's; it stays where it is.
      if (!askKeys.has(card.ask.key)) return;
      const headCard = head.card!;
      if (headCard.state !== card.state || headCard.ask !== card.ask) {
        (out ??= entries.slice())[at!] = {
          ...head,
          card: { ...headCard, state: card.state, ask: card.ask },
        };
      }
      if (!entry.folded) (out ??= entries.slice())[index] = { ...entry, folded: true };
      return;
    }
    if (card.state !== "new") return;
    const key = `new:${card.ticketId}`;
    const at = first.get(key);
    if (at === undefined) {
      first.set(key, index);
      return;
    }
    const head = (out ?? entries)[at]!;
    if (head.card) {
      const same = head.card === card;
      if (!same) {
        // It stays where, and says when, the task's first card was posted.
        const latest = { ...card, postedAt: head.card.postedAt };
        (out ??= entries.slice())[at] = { ...head, card: latest };
      }
    }
    if (!entry.folded) (out ??= entries.slice())[index] = { ...entry, folded: true };
  });
  return out ?? entries;
}

function isOpenNewCard(entry: RecordingNotice, ticketId: string): boolean {
  return (
    entry.kind === "task_notice" &&
    !entry.folded &&
    entry.card?.state === "new" &&
    entry.card.ticketId === ticketId
  );
}

interface RecordingNotice {
  kind: string;
  itemId?: string;
  card?: TaskProgressCard;
  folded?: boolean;
  recording?: TaskRecording;
  handOffLine?: string;
}

/**
 * Show each recording line only until its record call ends. Its task's New card then
 * takes the line's place, wherever the card was posted; a call that filed nothing, or a
 * task with no New card, leaves the line folded away. A hand-off's card instead stays
 * where it was posted, marked with its line for {@link placeHandOffCards}. Settling items
 * never show. Run before {@link foldAnsweredCards}, so later New cards update the one in
 * the line's place. Returns the same array when nothing changes; changed entries are
 * copies.
 */
export function foldRecordingLines<T extends RecordingNotice>(entries: T[]): T[] {
  const lines = new Map<string, number>();
  const settledFor = new Map<string, number>();
  const handOffs = new Set<number>();
  let out: T[] | null = null;
  const put = (index: number, entry: T) => {
    (out ??= entries.slice())[index] = entry;
  };
  const fold = (index: number) => {
    const entry = (out ?? entries)[index]!;
    if (!entry.folded) put(index, { ...entry, folded: true });
  };
  // It keeps the line's id, so the row doesn't remount where the line stood.
  const takeSlot = (at: number, index: number, card: T) => {
    const line = (out ?? entries)[at]!.itemId;
    if (handOffs.has(at) && line !== undefined) {
      if (card.handOffLine !== line) put(index, { ...card, handOffLine: line });
      return;
    }
    put(at, { ...card, itemId: line, folded: false });
    fold(index);
  };
  entries.forEach((entry, index) => {
    if (entry.kind !== "task_notice") return;
    const recording = entry.recording;
    if (recording && !recording.settles) {
      lines.set(recording.id, index);
      if (recording.handOff) handOffs.add(index);
      return;
    }
    if (recording?.settles) {
      fold(index);
      const at = lines.get(recording.id);
      if (at === undefined) return;
      lines.delete(recording.id);
      fold(at);
      const ticketId = recording.ticketId;
      if (!ticketId) return;
      // A task filed with its plan posts its New card before the call ends.
      for (let posted = at + 1; posted < index; posted++) {
        const earlier = (out ?? entries)[posted]!;
        if (isOpenNewCard(earlier, ticketId)) {
          takeSlot(at, posted, earlier);
          return;
        }
      }
      settledFor.set(ticketId, at);
      return;
    }
    const card = entry.card;
    if (!card) return;
    const at = settledFor.get(card.ticketId);
    if (at === undefined) return;
    // Only the task's next card can be the one its call filed.
    settledFor.delete(card.ticketId);
    if (isOpenNewCard(entry, card.ticketId)) takeSlot(at, index, entry);
  });
  return out ?? entries;
}

/**
 * Show each hand-off's New card right below the reply that announces it: the turn's
 * first reply after the hand-off's line. A card posted after that reply stays where it
 * is, and so does one whose reply hasn't come yet. Cards for one reply keep their order.
 * Moves entries, so it runs on the finished bubbles and its result is never reused as a
 * cached prefix. Returns the same array when nothing moves.
 */
export function placeHandOffCards<T extends RecordingNotice>(entries: T[]): T[] {
  const moves: { from: number; after: number }[] = [];
  entries.forEach((entry, index) => {
    const line = entry.handOffLine;
    if (line === undefined || entry.folded) return;
    let at = index - 1;
    while (at >= 0 && entries[at]!.itemId !== line) at--;
    if (at < 0) return;
    for (let reply = at + 1; reply < entries.length; reply++) {
      const kind = entries[reply]!.kind;
      if (kind === "user") return;
      if (kind !== "assistant") continue;
      if (index < reply) moves.push({ from: index, after: reply });
      return;
    }
  });
  if (!moves.length) return entries;
  const order = entries.map((_, index) => index);
  const last = new Map<number, number>();
  for (const { from, after } of moves) {
    order.splice(order.indexOf(from), 1);
    order.splice(order.indexOf(last.get(after) ?? after) + 1, 0, from);
    last.set(after, from);
  }
  return order.map((index) => entries[index]!);
}

/**
 * A notice's text as plain runs and task references (`T-12`), so each reference can
 * link. `at` is the reference's offset in the text, which keys it even when a task is
 * named twice.
 */
export function splitTaskReferences(text: string): (string | { reference: string; at: number })[] {
  const parts: (string | { reference: string; at: number })[] = [];
  let at = 0;
  text.split(/\b(T-[1-9][0-9]{0,14})\b/).forEach((part, index) => {
    if (part !== "") parts.push(index % 2 === 1 ? { reference: part, at } : part);
    at += part.length;
  });
  return parts;
}
