// Strict Omni-chat render allowlist at the transcript & block-renderer boundary.
//
// In normal Omni Agent chats (unless a Manager explicitly clicks "Open internals"),
// ONLY the following may render:
//   - Human user messages
//   - Assistant prose (including fenced diff-first cards such as TaskProgressCard & AutomationChip)
//   - Approved diff-first cards: AskUserQuestion / elicitations, MemoryWriteUndoCard, SkillSaveCard
//   - Calm `host_note` markers and user-facing error banners
//
// Everything else (inter-session wake/routing messages, wait-helper/timer notices,
// subagent handoff headers, raw recovery prompts, raw tool calls, reasoning traces)
// is hidden by default.

import { parseMemoryWriteResult } from "@/components/blocks/MemoryWriteUndoCard";
import {
  isDeleteConfirmationToolName,
  parseDeleteConfirmationCard,
} from "@/components/blocks/DeleteConfirmationCard";
import { isSkillSaveToolName, parseSkillSaveCard } from "@/components/blocks/SkillSaveCard";
import { isTextBlock, type MessageContentBlock } from "@/lib/blocks";
import type { Bubble, RenderItem } from "@/lib/renderItems";
import { splitSessionMessageOrigin } from "@/lib/sessionMessageOrigin";
import {
  isClaudeAgentMessageContent,
  isSystemUserContent,
  parseSystemMessage,
  type SystemMessageKind,
} from "@/lib/systemMessage";

function userTextFromContent(content: readonly MessageContentBlock[]): string {
  return content
    .filter(isTextBlock)
    .map((block) => block.text)
    .join("\n");
}

const MEMORY_WRITE_TOOL_NAMES = new Set(["memory_write", "mcp__omnigent__memory_write"]);

// Patterns for internal plumbing that can arrive on role="user" outside the
// structured `[System: ...]` parser (wait-helper/timer completions, subagent
// routing headers, and raw host/session recovery prompts).
const INTERNAL_CONTROL_PATTERNS: readonly RegExp[] = [
  /^\[System:\s*/i,
  /^\[Message from session\b/i,
  /^\[Timer\b/i,
  /^\[Wait\b/i,
  /^\[Host recovery\b/i,
  /^\[Recovery\b/i,
  /^\[Subagent\b/i,
  /^Another Claude session sent a message/i,
  /^A peer session sent a message/i,
  /^<task-notification>/i,
  /^<teammate-message\b/i,
  /^<agent-message\b/i,
];

/** Only calm host restart/update notes are allowlisted among system markers in Omni Agent chat. */
export function isAllowlistedOmniSystemKind(kind: SystemMessageKind): boolean {
  return kind === "host_note";
}

/** True when user-role text is internal runtime/orchestration plumbing rather than human input. */
export function isInternalOmniControlText(text: string): boolean {
  const trimmed = text.trimStart();
  if (!trimmed) return false;
  return INTERNAL_CONTROL_PATTERNS.some((pattern) => pattern.test(trimmed));
}

/** Strict item-level allowlist for assistant bubbles in normal Omni Agent chats. */
export function isAllowlistedOmniRenderItem(item: RenderItem): boolean {
  switch (item.kind) {
    case "text":
      return item.text.trim().length > 0;
    case "elicitation":
      return true;
    case "error":
      return true;
    case "tool": {
      if (
        MEMORY_WRITE_TOOL_NAMES.has(item.execution.name) &&
        item.state === "output-available" &&
        parseMemoryWriteResult(item.execution.arguments, item.output) !== null
      ) {
        return true;
      }
      if (
        isSkillSaveToolName(item.execution.name) &&
        item.state === "output-available" &&
        parseSkillSaveCard(item.output) !== null
      ) {
        return true;
      }
      if (
        isDeleteConfirmationToolName(item.execution.name) &&
        item.state === "output-available" &&
        parseDeleteConfirmationCard(item.output) !== null
      ) {
        return true;
      }
      return item.execution.name === "AskUserQuestion";
    }
    default:
      return false;
  }
}

/** Strict bubble-level allowlist for normal Omni Agent transcripts. */
export function isAllowlistedOmniBubble(bubble: Bubble): boolean {
  switch (bubble.kind) {
    case "user": {
      if (isClaudeAgentMessageContent(bubble.content)) return false;
      const text = userTextFromContent(bubble.content);
      if (splitSessionMessageOrigin(text) !== null) return false;
      if (isSystemUserContent(bubble.content)) {
        const parsed = parseSystemMessage(text);
        return parsed !== null && isAllowlistedOmniSystemKind(parsed.kind);
      }
      if (bubble.content.every(isTextBlock) && isInternalOmniControlText(text)) {
        return false;
      }
      return true;
    }
    case "assistant":
      return bubble.items.some(isAllowlistedOmniRenderItem);
    case "subagent_activity":
      return false;
    default:
      return false;
  }
}
