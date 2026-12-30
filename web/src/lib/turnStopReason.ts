import { type AnyBlock, LIVE_ITEM_PREFIX } from "./blocks";
import { isFinishedText } from "./factoryReply";
import type { RenderItem } from "./renderItems";
import { isSystemUserContent } from "./systemMessage";

/** Why a turn ended before the agent replied. */
export type TurnStopCause =
  "app_restarted" | "host_offline" | "turn_limit" | "blocked_step" | "no_reply";

/** Plain-words reasons, shared by the chat notice and the plan pill. */
export const TURN_STOP_REASONS: Record<TurnStopCause, { reason: string; short: string }> = {
  app_restarted: { reason: "The app restarted while it was working.", short: "app restarted" },
  host_offline: {
    reason: "Its computer went offline.",
    short: "computer offline",
  },
  turn_limit: { reason: "It reached its turn limit.", short: "turn limit" },
  blocked_step: {
    reason: "A step was waiting for an answer in the terminal.",
    short: "waiting in terminal",
  },
  no_reply: { reason: "Its turn ended without a reply.", short: "no reply" },
};

/** Failures that cut a turn off mid-work: the chat offers to reconnect and continue. */
export const TURN_CUT_OFF_ERROR_CODES = new Set(["runner_disconnected", "server_restarted"]);

/** How soon after a turn's last work a restart must come to be blamed for stopping it. */
const RESTART_CUTOFF_WINDOW_S = 10 * 60;

export function turnStoppedHeadline(agentName?: string | null): string {
  return `${agentName?.trim() || "The agent"} stopped before finishing`;
}

/**
 * Whether a settled turn's work ends on a tool call that never returned, with no
 * reply after it: the turn was cut off rather than finished.
 */
export function turnEndedWithoutReply(items: readonly RenderItem[]): boolean {
  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i]!;
    if (item.kind === "reasoning" || item.kind === "subagent_activity") continue;
    return item.kind === "tool" && item.state === "no-output";
  }
  return false;
}

/**
 * The likeliest cause of a turn that stopped early.
 *
 * @param lastActivityS - Epoch seconds of the turn's last recorded work.
 * @param serverStartedAtS - Epoch seconds the app server last started, when known.
 * @param errorCode - The turn's failure code, if it recorded one.
 */
export function turnStopCause({
  lastActivityS,
  serverStartedAtS,
  errorCode,
}: {
  lastActivityS: number | null;
  serverStartedAtS: number | null;
  errorCode?: string | null;
}): TurnStopCause {
  if (lastActivityS !== null && serverStartedAtS !== null) {
    // Item stamps are whole seconds. A restart long after the turn's last work
    // (the next day's deploy) says nothing about why it stopped.
    const restartGapS = Math.floor(serverStartedAtS) - lastActivityS;
    if (restartGapS > 0 && restartGapS <= RESTART_CUTOFF_WINDOW_S) return "app_restarted";
  }
  // The server named its own restart, so the cause is the app, not the computer.
  if (errorCode === "server_restarted") return "app_restarted";
  if (errorCode && TURN_CUT_OFF_ERROR_CODES.has(errorCode)) return "host_offline";
  return "no_reply";
}

/**
 * Blocks a turn can record after its reply without changing that it answered: reasoning,
 * notices and markers, and what the user does next.
 */
const AFTER_REPLY_BLOCK_TYPES: ReadonlySet<AnyBlock["type"]> = new Set([
  "reasoning_start",
  "reasoning_chunk",
  "reasoning_block",
  "task_notice",
  "file",
  "compaction",
  "routing_decision",
  "harness_switch",
  "slash_command",
  "terminal_command",
]);

/** The run state a reply's settling depends on: how the session and its turn ended. */
export interface ReplyRunState {
  sessionStatus: string;
  activeResponse: { state: string } | null;
  interruptedResponseIds: readonly string[];
}

/**
 * Whether the latest turn's reply is still a live preview that the persisted
 * text hasn't replaced yet: the turn is settling, not stopped. A cut-off run
 * can leave its preview live without a response end, so a failed session, a
 * cancelled turn or a turn named as interrupted counts as a stop.
 */
export function turnReplyStillSettling(blocks: readonly AnyBlock[], run: ReplyRunState): boolean {
  if (run.sessionStatus === "failed") return false;
  if (run.activeResponse?.state === "cancelled" || run.activeResponse?.state === "failed") {
    return false;
  }
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const block = blocks[i]!;
    if (block.type === "response_end") {
      if (block.status !== "completed") return false;
      continue;
    }
    if (AFTER_REPLY_BLOCK_TYPES.has(block.type)) continue;
    return (
      block.type === "text_done" &&
      block.ctx.itemId?.startsWith(LIVE_ITEM_PREFIX) === true &&
      !run.interruptedResponseIds.includes(block.ctx.responseId) &&
      block.previewInterrupted !== true &&
      block.interrupted !== true
    );
  }
  return false;
}

/** A message the user sent that the agent may not have taken yet. */
interface UnstartedMessage {
  initialDraft?: unknown;
  pendingId?: string;
  tempId: string;
}

/** The run state a newer message's turn depends on. */
export interface NewTurnRunState extends ReplyRunState {
  stopRequested: boolean;
  pendingUserMessages: readonly UnstartedMessage[];
  failedInputs: readonly { pendingId: string }[];
}

/**
 * Whether the user sent a newer message whose turn hasn't rendered yet. A
 * message sent instead of answering a question resolves the question and can
 * leave the session idle for a beat before the new turn runs: the old turn
 * was replaced, not stopped. A Stop, a failed session or a failed send still
 * counts as a stop. A queued message that outlived a turn edge still counts:
 * the edge that ends the replaced turn is what marks it.
 */
export function newTurnStillStarting(blocks: readonly AnyBlock[], run: NewTurnRunState): boolean {
  if (run.sessionStatus === "failed" || run.stopRequested) return false;
  if (run.activeResponse?.state === "cancelled" || run.activeResponse?.state === "failed") {
    return false;
  }
  const failed = new Set(run.failedInputs.map((input) => input.pendingId));
  const awaitingSend = run.pendingUserMessages.some(
    (message) =>
      message.initialDraft === undefined && !failed.has(message.pendingId ?? message.tempId),
  );
  if (awaitingSend) return true;
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const block = blocks[i]!;
    if (AFTER_REPLY_BLOCK_TYPES.has(block.type)) continue;
    // Only a message this page sent and saw committed: history has no turn
    // edges, so a reloaded message with nothing after it may have been stopped.
    // Runner markers (an interrupt, a restart note) aren't the person's message.
    return (
      block.type === "user_message" &&
      block.stableKey !== undefined &&
      !isSystemUserContent(block.content)
    );
  }
  return false;
}

/**
 * Whether the latest turn finished on a reply, leaving the next move to the
 * user, rather than being stopped, failing or ending on unfinished work.
 */
export function turnEndedWithReply(blocks: readonly AnyBlock[]): boolean {
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const block = blocks[i]!;
    if (block.type === "response_end") {
      if (block.status !== "completed") return false;
      continue;
    }
    if (AFTER_REPLY_BLOCK_TYPES.has(block.type)) continue;
    return isFinishedText(block) && block.phase !== "commentary";
  }
  return false;
}
