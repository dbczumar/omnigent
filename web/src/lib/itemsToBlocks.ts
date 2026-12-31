// Translate persisted `ConversationItem`s into a flat `AnyBlock[]` —
// the same shape the live `BlockStream` reducer produces during
// streaming. The store holds a single block list regardless of source
// (history vs live), and the renderer walks that list.
//
// Every emitted block carries `ctx.responseId` + `ctx.itemId` so the
// renderer can group by response for bubble layout and key by item id
// for stable React keys. User-message items become `UserMessageBlock`s
// in the same flat list (so the bubble walker doesn't special-case
// "where did the user input come from").

import {
  type AskUserQuestionPayload,
  castAskUserQuestionPayload,
  exitPlanModePlan,
} from "./askUserQuestion";
import {
  type AnyBlock,
  type BlockContext,
  type CompactionBlock,
  type ElicitationBlock,
  type ErrorBlock,
  type HarnessSwitchBlock,
  type TaskNoticeBlock,
  type NativeToolBlock,
  type ReasoningBlock,
  type RoutingDecisionBlock,
  type SlashCommandBlock,
  type TerminalCommandBlock,
  type TextDone,
  type ToolExecution,
  type ToolGroup,
  type ToolResultBlock,
  type UserMessageBlock,
  answeredElicitationItemId,
  slashCommandEchoItemId,
  slashCommandEchoText,
  structuredErrorFields,
} from "./blocks";
import { BlockStream, formatNativeLabel, formatToolArgsBrief } from "./blockStream";
import {
  type ApprovalVerdictItem,
  type CompactionItem,
  type ConversationItem,
  type ErrorItem,
  type FunctionCallItem,
  type FunctionCallOutputItem,
  type MessageItem,
  type NativeToolItem,
  type ReasoningItem,
  type RoutingDecisionItem,
  type SlashCommandItem,
  type TerminalCommandItem,
  assistantMessagePhase,
  isCompactionItem,
  isErrorItem,
  isFunctionCallItem,
  isFunctionCallOutputItem,
  isMessageItem,
  isNativeToolItem,
  isReasoningItem,
  isApprovalVerdictItem,
  isRoutingDecisionItem,
  isSlashCommandItem,
  isTerminalCommandItem,
  terminalCommandSubmission,
} from "./conversationItems";
import { readHarnessSwitch } from "./harnessSwitch";
import { nativeCodingAgentForAgentName, nativePolicyNameForAgentName } from "./nativeCodingAgents";
import { routingExtrasFromWire } from "./routingDecision";
import { parseEvent } from "./sse";
import { readTaskNotice } from "./taskNotice";
import { isClaudeAgentMessageContent, taskNotificationMarkerContent } from "./systemMessage";
import { readSubagentActivity } from "./subagentActivity";
import { subagentHandbackReport } from "./subagentHandback";
import { readTaskActivity } from "./taskActivity";
import { FILE_EDIT_TOOL_NAMES } from "./toolEditDiff";

// Claude built-ins whose call is a question TO the user rather than work
// the agent did on its own. The elicitation that carried the card is
// never persisted, so history rebuilds it from the call and its result.
const ASK_USER_QUESTION_TOOL = "AskUserQuestion";
const EXIT_PLAN_MODE_TOOL = "ExitPlanMode";

// Claude Code's ExitPlanMode result opens with this when the user
// approved; a rejection returns the feedback they typed instead.
const PLAN_APPROVED_PREFIX = "User has approved your plan";

// Denial reasons the permission hook gives when nobody answered a native
// tool's web card; the tool result is the reason itself. Keep in step with
// omnigent/native/permission_denials.py.
const STOPPED_PERMISSION_REASON =
  "The user stopped this turn before answering the permission request for this tool call. " +
  "They did not reject it. Don't retry it; wait for the user's next message.";
const UNANSWERED_PERMISSION_REASON =
  "The permission request for this tool call ended before the user answered it. " +
  "They did not reject it. Don't retry it; tell the user the request expired and wait " +
  "for their reply.";
// Claude Code's own result for a call whose permission prompt a Stop ended:
// it records this even when the hook denied first with the stopped reason,
// then its interrupt record. The variants that carry the user's feedback, or
// say the call was stopped while running, aren't a stopped prompt, so only
// the bare text matches, and only with the interrupt record right after it.
const CLAUDE_TOOL_USE_INTERRUPT_RECORD = "[Request interrupted by user for tool use]";
const CLAUDE_REJECTED_PERMISSION_REASON =
  "The user doesn't want to proceed with this tool use. The tool use was rejected " +
  "(eg. if it was a file edit, the new_string was NOT written to the file). " +
  "STOP what you are doing and wait for the user to tell you how to proceed.";
// Claude Code wraps some failed tool results in this tag.
const TOOL_USE_ERROR_RE = /^<tool_use_error>([\s\S]*)<\/tool_use_error>$/;
// The server truncates a live card's preview to this many characters.
const CONTENT_PREVIEW_MAX_CHARS = 1024;

// Each answer in an AskUserQuestion result is quoted against its question:
// `Your questions have been answered: "<question>"="<answer>", ...`.
const ANSWER_SEPARATOR = '"="';

/**
 * Walk persisted items in arrival order and emit a flat block list.
 *
 * Preserves item order. User-message items become `UserMessageBlock`s
 * carrying their full `content` (text + image + file) — attachment
 * rendering can read the content directly without going through a
 * pre-flattened `userText` string.
 *
 * Items without a `response_id` are silently skipped (defensive — the
 * server's persistence path always sets one).
 */
export function itemsToBlocks(items: ConversationItem[]): AnyBlock[] {
  const blocks: AnyBlock[] = [];
  const outputs = toolOutputsByCallId(items);
  const interrupted = callIdsInterruptedAtTheirOutput(items);
  const agents = agentNamesByResponseId(items);
  const handbacks = new Set<string>();
  for (const item of items) {
    if (!item.response_id) continue;
    if (isFunctionCallItem(item)) {
      const args = parsedArguments(item);
      const report = handbackReportBlock(item, args);
      if (report !== null) {
        handbacks.add(item.call_id);
        blocks.push(report);
        continue;
      }
      const card = answeredElicitationBlock(
        item,
        args,
        outputs.get(item.call_id),
        interrupted.has(item.call_id),
      );
      if (card !== null) blocks.push(card);
      blocks.push(functionCallToBlock(item, args));
      continue;
    }
    if (isApprovalVerdictItem(item)) {
      const card = answeredApprovalCard(item);
      if (card !== null) blocks.push(card);
      continue;
    }
    // The handback's result only confirms delivery; the report already shows.
    if (isFunctionCallOutputItem(item) && handbacks.has(item.call_id)) continue;
    if (isSlashCommandItem(item)) {
      const echo = skillEchoBlock(item);
      if (echo !== null) blocks.push(echo);
    }
    const block = itemToBlock(item, agents.get(item.response_id));
    if (block !== null) blocks.push(block);
  }
  return blocks;
}

function agentNamesByResponseId(items: ConversationItem[]): Map<string, string | null> {
  const agents = new Map<string, string | null>();
  for (const item of items) {
    if (
      !item.response_id ||
      !(
        (isMessageItem(item) && item.role === "assistant") ||
        isFunctionCallItem(item) ||
        isReasoningItem(item)
      )
    ) {
      continue;
    }
    const name = item.model?.trim();
    if (!name) continue;
    const previous = agents.get(item.response_id);
    // A model id on routing/compaction items is not an agent identity. Multiple
    // speakers in one response are also insufficient to attribute its error.
    agents.set(item.response_id, previous === undefined || previous === name ? name : null);
  }
  return agents;
}

/** Calls whose result is followed straight away by Claude Code's interrupt record. */
function callIdsInterruptedAtTheirOutput(items: ConversationItem[]): Set<string> {
  const interrupted = new Set<string>();
  items.forEach((item, index) => {
    const next = items[index + 1];
    if (
      isFunctionCallOutputItem(item) &&
      next !== undefined &&
      isMessageItem(next) &&
      next.role === "user" &&
      next.content.some(
        (block) =>
          block.type === "input_text" && block.text?.trim() === CLAUDE_TOOL_USE_INTERRUPT_RECORD,
      )
    ) {
      interrupted.add(item.call_id);
    }
  });
  return interrupted;
}

function toolOutputsByCallId(items: ConversationItem[]): Map<string, string> {
  const outputs = new Map<string, string>();
  for (const item of items) {
    if (isFunctionCallOutputItem(item)) outputs.set(item.call_id, item.output);
  }
  return outputs;
}

/**
 * Rebuild the answered question / plan card for a gated Claude built-in.
 *
 * The card the user answered rode an elicitation, which is never
 * persisted — so on reload the only trace of the exchange is the tool
 * call and the result carrying what the user picked. Reconstructing a
 * responded card from that pair puts the question and the answer back
 * in the transcript, alongside the tool row the live stream also shows.
 *
 * @param item - The persisted ``AskUserQuestion`` / ``ExitPlanMode`` call.
 * @param args - The parsed arguments shared with the tool row.
 * @param output - The paired tool result, or undefined when this batch of
 *   items doesn't hold it (still outstanding, or split across history
 *   pages). Without it the answer is unknown, so no card is rebuilt.
 * @param interrupted - Whether Claude Code's interrupt record follows it.
 * @returns The responded card, or ``null`` when this isn't a gated
 *   question / plan call or its answer can't be recovered.
 */
function answeredElicitationBlock(
  item: FunctionCallItem,
  args: Record<string, unknown>,
  output: string | undefined,
  interrupted: boolean,
): ElicitationBlock | null {
  if (output === undefined) return null;
  const unanswered = nativeCodingAgentForAgentName(ctxFor(item).agent)
    ? unansweredPermissionResponse(output, interrupted)
    : null;
  if (item.name !== ASK_USER_QUESTION_TOOL && item.name !== EXIT_PLAN_MODE_TOOL) {
    return unanswered === null ? null : unansweredPermissionCard(item, args, unanswered);
  }
  if (item.name === EXIT_PLAN_MODE_TOOL) {
    if (exitPlanModePlan(args) === null) return null;
    return {
      ...elicitationShell(item),
      exitPlanMode: args,
      response:
        unanswered ??
        (output.startsWith(PLAN_APPROVED_PREFIX)
          ? { action: "accept" }
          : { action: "decline", content: { feedback: output } }),
    };
  }
  const payload = castAskUserQuestionPayload(args);
  if (payload === null) return null;
  if (unanswered !== null) {
    return { ...elicitationShell(item), askUserQuestion: args, response: unanswered };
  }
  const answers = answersFromToolResult(payload, output);
  if (Object.keys(answers).length === 0) return null;
  return {
    ...elicitationShell(item),
    askUserQuestion: args,
    response: { action: "accept", content: answers },
  };
}

/**
 * Rebuild an approval card from the verdict the server saved when it was answered.
 *
 * The saved request goes through the same parser and reducer as a live or
 * cold-loaded card, so the responded card renders the same way. Question and
 * plan cards are skipped: history already rebuilds them from their tool call.
 */
function answeredApprovalCard(item: ApprovalVerdictItem): ElicitationBlock | null {
  const event = parseEvent("response.elicitation_request", item.request);
  if (event === null) return null;
  const [card] = new BlockStream().reduceSync([event]);
  if (card?.type !== "elicitation" || card.askUserQuestion || card.exitPlanMode) return null;
  // The card speaks for the agent; the answerer is not its author.
  const { createdBy: _answerer, ...ctx } = ctxFor(item);
  const { nativeDelivery: _delivery, ...answered } = card;
  return {
    ...answered,
    ctx,
    status: "responded",
    response: { action: item.action, ...(item.content ? { content: item.content } : {}) },
  };
}

/**
 * The card outcome a native tool's result records when its permission
 * prompt ended without an answer, or ``null`` for any other result.
 *
 * The whole result must be the hook's denial, so a tool that merely prints
 * the reason (a file read, a search) is not mistaken for one.
 */
function unansweredPermissionResponse(
  output: string,
  interrupted: boolean,
): ElicitationBlock["response"] {
  const trimmed = output.trim();
  const denial = (TOOL_USE_ERROR_RE.exec(trimmed)?.[1] ?? trimmed).trim();
  if (
    denial === STOPPED_PERMISSION_REASON ||
    (interrupted && denial === CLAUDE_REJECTED_PERMISSION_REASON)
  ) {
    return { action: "cancel" };
  }
  if (denial === UNANSWERED_PERMISSION_REASON) {
    return { action: "auto_resolved", reason: "unanswered" };
  }
  return null;
}

/**
 * Rebuild a native tool's permission card that ended without an answer.
 *
 * Only a stop or an expired prompt leaves a trace in the tool result: the
 * hook's denial reason. Approved and rejected cards leave none, so they are
 * not rebuilt.
 */
function unansweredPermissionCard(
  item: FunctionCallItem,
  args: Record<string, unknown>,
  response: NonNullable<ElicitationBlock["response"]>,
): ElicitationBlock {
  const shell = elicitationShell(item);
  const asker = nativeCodingAgentForAgentName(shell.ctx.agent)?.displayName ?? "The agent";
  const fileEdit = FILE_EDIT_TOOL_NAMES.includes(item.name)
    ? { toolName: item.name, toolInput: args }
    : null;
  return {
    ...shell,
    message: `${asker} wants to call **${item.name}**`,
    contentPreview: `${item.name}(${item.arguments || "{}"})`.slice(0, CONTENT_PREVIEW_MAX_CHARS),
    fileEdit,
    gatedToolInput: fileEdit === null ? args : null,
    response,
  };
}

/**
 * Stable identity of a tool permission card that ended without an answer,
 * or ``null`` for any other card.
 *
 * The live card and the copy `unansweredPermissionCard` rebuilds carry
 * different elicitation ids, so a merge that sees both pairs them on the
 * outcome, the tool and its whole input, compared parsed since the server
 * and the transcript serialize it differently. The truncated preview is
 * only a fallback for a card that arrived without its input.
 */
export function unansweredPermissionCardKey(block: ElicitationBlock): string | null {
  const response = block.response;
  if (block.phase !== "pre_tool_use" || !response) return null;
  const outcome =
    response.action === "cancel"
      ? "cancel"
      : response.action === "auto_resolved" && response.reason === "unanswered"
        ? "unanswered"
        : null;
  if (outcome === null) return null;
  const open = block.contentPreview.indexOf("(");
  const toolName =
    block.fileEdit?.toolName ?? (open > 0 ? block.contentPreview.slice(0, open) : "");
  const input = block.fileEdit?.toolInput ?? block.gatedToolInput;
  if (input) return `${outcome}:${toolName}:${stableJson(input)}`;
  return `${outcome}:preview:${block.contentPreview}`;
}

function stableJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableJson).join(",")}]`;
  if (value !== null && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      a < b ? -1 : a > b ? 1 : 0,
    );
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${stableJson(v)}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

/**
 * The fields a rebuilt card shares regardless of which built-in it came
 * from. The elicitation id is deliberately unresolvable — a responded
 * card renders no buttons, and the live id it was answered through is
 * long gone. ``policyName`` names the vendor so the card reads "Claude
 * Code" like the live one did.
 */
function elicitationShell(item: FunctionCallItem): Omit<ElicitationBlock, "response"> {
  const ctx = ctxFor(item);
  return {
    type: "elicitation",
    ctx: { ...ctx, itemId: answeredElicitationItemId(item.id) },
    elicitationId: `answered:${item.call_id}`,
    message: "",
    phase: "pre_tool_use",
    policyName: nativePolicyNameForAgentName(ctx.agent),
    contentPreview: "",
    requestedSchema: {},
    status: "responded",
  };
}

/**
 * Recover the answer the user picked for each question from Claude
 * Code's ``AskUserQuestion`` result text.
 *
 * The result quotes every answer against its question —
 * ``"<question>"="<answer>"`` — but neither side is escaped, so a
 * question containing a quote defeats generic parsing. Searching for
 * each known question verbatim sidesteps that: the questions come from
 * the call's own arguments, so they match exactly.
 *
 * @returns Question text → answer, keyed the way ``ApprovalCard``
 *   reads submitted answers. Empty when the result names no question.
 */
function answersFromToolResult(
  payload: AskUserQuestionPayload,
  output: string,
): Record<string, string> {
  const answers: Record<string, string> = {};
  for (const question of payload.questions) {
    const at = output.indexOf(`"${question.question}${ANSWER_SEPARATOR}`);
    if (at === -1) continue;
    const from = at + question.question.length + 1 + ANSWER_SEPARATOR.length;
    const end = answerEnd(output, from, payload.questions);
    answers[question.question] = output.slice(from, end);
  }
  return answers;
}

/**
 * Where the answer that starts at ``from`` ends. Answers are not escaped, so one can hold
 * quotes of its own (a session marker's title). It ends at the next answer's
 * ``", "<question>"=`` boundary; the last answer ends at the last quote, as the trailing
 * sentence has none.
 */
function answerEnd(
  output: string,
  from: number,
  questions: AskUserQuestionPayload["questions"],
): number {
  let next = -1;
  for (const question of questions) {
    const at = output.indexOf(`", "${question.question}${ANSWER_SEPARATOR}`, from);
    if (at !== -1 && (next === -1 || at < next)) next = at;
  }
  if (next !== -1) return next;
  const last = output.lastIndexOf('"');
  return last >= from ? last : output.length;
}

function itemToBlock(item: ConversationItem, agentName?: string | null): AnyBlock | null {
  const data = item as unknown as Record<string, unknown>;
  // A standalone divider, like a compaction marker; it must not fold into a notice.
  const harnessSwitch = readHarnessSwitch(data);
  if (harnessSwitch) return harnessSwitchToBlock(item, harnessSwitch);
  const taskNotice = readTaskNotice(data);
  if (taskNotice) {
    return {
      type: "task_notice",
      ctx: ctxFor(item),
      text: taskNotice.text,
      outcome: taskNotice.outcome,
      ticketId: taskNotice.ticketId,
      detail: taskNotice.detail,
      card: taskNotice.card,
      recording: taskNotice.recording,
      ...(taskNotice.rewrites ? { rewrites: true } : {}),
    } satisfies TaskNoticeBlock;
  }
  // Task markers place and fold like sub-agent markers, so they share the notice kind.
  if (readSubagentActivity(data) || readTaskActivity(data)) {
    return {
      type: "native_tool",
      ctx: ctxFor(item),
      toolType: "subagent_activity",
      label: formatNativeLabel("subagent_activity", data),
      data,
    };
  }
  if (isMessageItem(item) && item.role === "user") {
    if (!item.is_meta && (item.created_by || item.user_authored === true)) {
      return userMessageToBlock(item);
    }
    if (isClaudeAgentMessageContent(item.content)) return null;
    // Claude Code's background-task wake: the CLI injects a
    // `<task-notification>` user entry (mirrored with `is_meta`) and
    // starts a new turn on it. Render it as a muted system marker so the
    // answer it interrupts keeps its own bubble instead of folding into
    // the follow-up work's "Worked for" row.
    const marker = taskNotificationMarkerContent(item.content);
    if (marker !== null) {
      return { ...userMessageToBlock(item), content: marker };
    }
  }
  if (isMessageItem(item) && item.is_meta === true) {
    return null;
  }
  if (isMessageItem(item) && item.role === "user") {
    // Hide the compaction summary message injected by Claude Code
    // after /compact. It starts with a distinctive prefix and is
    // part of the model's context (needed for resume) but should
    // not be shown as a chat bubble in the web UI.
    if (isCompactionSummaryMessage(item)) {
      return null;
    }
    return userMessageToBlock(item);
  }
  if (isMessageItem(item) && item.role === "assistant") {
    return assistantMessageToBlock(item);
  }
  if (isFunctionCallOutputItem(item)) {
    return functionCallOutputToBlock(item);
  }
  if (isErrorItem(item)) {
    return errorToBlock(item, agentName);
  }
  if (isReasoningItem(item)) {
    return reasoningToBlock(item);
  }
  if (isNativeToolItem(item)) {
    return nativeToolToBlock(item);
  }
  if (isCompactionItem(item)) {
    return compactionToBlock(item);
  }
  if (isSlashCommandItem(item)) {
    return slashCommandToBlock(item);
  }
  if (isRoutingDecisionItem(item)) {
    return routingDecisionToBlock(item);
  }
  if (isTerminalCommandItem(item)) {
    return terminalCommandToBlock(item);
  }
  // Unknown future item types — skip silently so the page still renders.
  return null;
}

/**
 * Detect the compaction summary message injected by Claude Code after
 * `/compact`. The message carries the conversation summary for the
 * model's context but should not render as a user chat bubble.
 */
function isCompactionSummaryMessage(item: MessageItem): boolean {
  const prefix = "This session is being continued from a previous conversation";
  for (const block of item.content) {
    if (block.type === "input_text" && typeof block.text === "string") {
      if (block.text.startsWith(prefix)) {
        return true;
      }
    }
  }
  return false;
}

function userMessageToBlock(item: MessageItem): UserMessageBlock {
  return {
    type: "user_message",
    ctx: ctxFor(item),
    // Forward the full content array verbatim so the renderer can
    // pluck text, images, and files without the translator imposing
    // an interpretation. Cast restricts to the user-input subset
    // (input_text / input_image / input_file); output_text would only
    // appear on assistant messages and is excluded here.
    content: item.content.filter(
      (
        c,
      ): c is Extract<
        MessageItem["content"][number],
        { type: "input_text" | "input_image" | "input_file" }
      > => c.type === "input_text" || c.type === "input_image" || c.type === "input_file",
    ),
    ...(typeof item.origin === "string" ? { origin: item.origin } : {}),
  };
}

function assistantMessageToBlock(item: MessageItem): TextDone {
  const phase = assistantMessagePhase(item.phase);
  const text = item.content
    .filter((b): b is { type: "output_text"; text: string } => b.type === "output_text")
    .map((b) => b.text)
    .join("");
  return {
    type: "text_done",
    ctx: ctxFor(item),
    fullText: text,
    hasCodeBlocks: text.includes("```"),
    ...(item.interrupted === true ? { interrupted: true } : {}),
    ...(phase !== undefined ? { phase } : {}),
  };
}

function parsedArguments(item: FunctionCallItem): Record<string, unknown> {
  try {
    return JSON.parse(item.arguments) as Record<string, unknown>;
  } catch {
    return {};
  }
}

/** A sub-agent's handback call rendered as its final answer, or ``null``. */
function handbackReportBlock(
  item: FunctionCallItem,
  args: Record<string, unknown>,
): TextDone | null {
  const report = subagentHandbackReport(item.name, args);
  if (report === null) return null;
  return {
    type: "text_done",
    ctx: ctxFor(item),
    fullText: report,
    hasCodeBlocks: report.includes("```"),
  };
}

function functionCallToBlock(item: FunctionCallItem, args: Record<string, unknown>): ToolGroup {
  const execution: ToolExecution = {
    name: item.name,
    arguments: args,
    argsSummary: formatToolArgsBrief(item.name, args),
    callId: item.call_id,
    agentName: item.model ?? "",
    executedBy: "server",
    output: null,
  };
  return {
    type: "tool_group",
    ctx: ctxFor(item),
    executions: [execution],
    iteration: 0,
  };
}

function functionCallOutputToBlock(item: FunctionCallOutputItem): ToolResultBlock {
  const ctx = ctxFor(item);
  return {
    type: "tool_result",
    ctx,
    name: "",
    callId: item.call_id,
    agentName: ctx.agent ?? "",
    output: item.output,
    ...(item.cancelled === true ? { cancelled: true } : {}),
  };
}

function errorToBlock(item: ErrorItem, agentName?: string | null): ErrorBlock {
  return {
    type: "error",
    ctx: ctxFor(item),
    source: item.source,
    code: item.code,
    message: item.message,
    ...(item.level ? { level: item.level } : {}),
    ...structuredErrorFields(item, agentName),
  };
}

function reasoningToBlock(item: ReasoningItem): ReasoningBlock {
  return {
    type: "reasoning_block",
    ctx: ctxFor(item),
    reasoningText: (item.content ?? []).map((block) => block.text).join("\n\n"),
    summaryText: item.summary.map((block) => block.text).join("\n\n"),
  };
}

function nativeToolToBlock(item: NativeToolItem): NativeToolBlock {
  // Native tool items carry provider-specific fields directly on the
  // item. Forward the whole record as `data` so the renderer can pluck
  // out provider-specific fields. The `formatNativeLabel` helper
  // matches the live reducer's output for consistency.
  const data = item as unknown as Record<string, unknown>;
  return {
    type: "native_tool",
    ctx: ctxFor(item),
    toolType: item.type,
    label: formatNativeLabel(item.type, data),
    data,
  };
}

function compactionToBlock(item: CompactionItem): CompactionBlock {
  return {
    type: "compaction",
    ctx: ctxFor(item),
  };
}

function harnessSwitchToBlock(
  item: ConversationItem,
  { from, to, carried }: { from: string; to: string; carried: boolean },
): HarnessSwitchBlock {
  return { type: "harness_switch", ctx: ctxFor(item), from, to, carried };
}

/**
 * Re-materialize a skill receipt's typed text as a user bubble. The
 * skill `slash_command` item is the only transcript record of the
 * user's send, so without this echo the message vanishes behind the
 * Skill indicator. Command receipts (`/effort`, `/model`, …) stay
 * indicator-only — they are state changes, not prose. A missing
 * ``kind`` defaults to skill, matching ``slashCommandToBlock``.
 */
function skillEchoBlock(item: SlashCommandItem): UserMessageBlock | null {
  if (item.kind === "command") return null;
  return {
    type: "user_message",
    ctx: { ...ctxFor(item), itemId: slashCommandEchoItemId(item.id) },
    content: [{ type: "input_text", text: slashCommandEchoText(item.name, item.arguments) }],
  };
}

function slashCommandToBlock(item: SlashCommandItem): SlashCommandBlock {
  // Coerce a missing ``output`` (server-side exclude_none) to null.
  // Default ``kind`` to ``"skill"`` for items persisted before the
  // field was added — matches the SSE shim in ``sse.ts``.
  return {
    type: "slash_command",
    ctx: ctxFor(item),
    kind: item.kind === "command" ? "command" : "skill",
    name: item.name,
    arguments: item.arguments,
    output: typeof item.output === "string" ? item.output : null,
  };
}

function routingDecisionToBlock(item: RoutingDecisionItem): RoutingDecisionBlock {
  return {
    type: "routing_decision",
    ctx: ctxFor(item),
    model: item.model,
    applied: item.applied,
    rationale: typeof item.rationale === "string" ? item.rationale : "",
    ...(item.agent !== undefined && { agent: item.agent }),
    routing: routingExtrasFromWire(item as unknown as Record<string, unknown>),
  };
}

function terminalCommandToBlock(item: TerminalCommandItem): TerminalCommandBlock {
  return {
    type: "terminal_command",
    submission: terminalCommandSubmission(item.submission),
    ctx: ctxFor(item),
    kind: item.kind,
    input: item.input ?? null,
    stdout: item.stdout ?? null,
    stderr: item.stderr ?? null,
  };
}

function ctxFor(item: ConversationItem): BlockContext {
  // `BlockContext.timestamp` is the page-relative live-streaming clock —
  // use 0 as a stable sentinel for historical items so timer affordances
  // stay live-only. The server's epoch `created_at` travels separately as
  // `createdAtS` (drives the completed-turn "Worked for" duration).
  // `agent` comes from the item's `model` field when present.
  const agent = "model" in item && typeof item.model === "string" ? item.model : null;
  const depth = agent ? (agent.match(/\./g)?.length ?? 0) : 0;
  // Preserve human authorship only when the server sent it.
  const createdBy =
    "created_by" in item && typeof item.created_by === "string" ? item.created_by : undefined;
  return {
    agent,
    depth,
    turn: 0,
    timestamp: 0,
    responseId: item.response_id,
    itemId: item.id,
    ...(createdBy !== undefined ? { createdBy } : {}),
    ...(typeof item.created_at === "number" && item.created_at > 0
      ? { createdAtS: item.created_at }
      : {}),
  };
}
