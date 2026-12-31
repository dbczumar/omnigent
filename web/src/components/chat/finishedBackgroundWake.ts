import type { Bubble } from "@/lib/renderItems";
import { parseSystemMessage } from "@/lib/systemMessage";
import { extractUserText, userMessageOrigin } from "@/components/chat/chatBubbleParts";
import { isTextBlock } from "@/lib/blocks";

/**
 * Whether a bubble is the row for a finished background command or monitor.
 *
 * Claude Code reports the result in its reply, so the row only repeats it. The wake block
 * itself stays in the bubble list, since it splits the answer before it from the follow-up
 * work. Only the row is hidden, and only for the "completed" label: a failed or stopped
 * wake stays, as does any message with a session-message origin.
 *
 * The `createdBy` and `origin` guards cover server-sent messages. Native transcript items
 * carry neither, so there a line a person typed that matches the marker text is hidden
 * along with the wake.
 *
 * :param bubble: One bubble from the transcript.
 * :returns: ``true`` when the row should not be shown.
 */
export function isFinishedBackgroundWakeBubble(bubble: Bubble): boolean {
  if (bubble.kind !== "user" || bubble.createdBy !== undefined || bubble.origin !== undefined) {
    return false;
  }
  if (!bubble.content.every(isTextBlock) || userMessageOrigin(bubble.content) !== null) {
    return false;
  }
  return parseSystemMessage(extractUserText(bubble.content))?.label === "Background task completed";
}
