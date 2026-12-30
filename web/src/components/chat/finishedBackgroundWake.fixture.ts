import type { ConversationItem } from "@/lib/conversationItems";

/**
 * Transcript items shaped like the claude-native bridge's output for one session: a request, the
 * narration sent before a background command, the command's wake record (an `is_meta` user
 * message, as the reader emits it), and the follow-up answer. These are literals that mirror that
 * shape, not a live capture.
 */
export const BRIDGE_WAKE_TRANSCRIPT_ITEMS = [
  {
    id: "u1",
    response_id: "resp_claude_bb82030dbc2bcaba32a90bf2e207a84a",
    type: "message",
    status: "completed",
    role: "user",
    content: [
      {
        type: "input_text",
        text: "Write a tiny CLI with tests",
      },
    ],
  },
  {
    id: "a1",
    response_id: "resp_claude_f55ff16f66f43360266b95db6f8fec01",
    type: "message",
    status: "completed",
    role: "assistant",
    content: [
      {
        type: "output_text",
        text: "Meanwhile I'll write the project.",
      },
    ],
    model: "Claude",
  },
  {
    id: "w1",
    response_id: "resp_claude_60c5590f72eef292f9545afc28bf63ca",
    type: "message",
    status: "completed",
    role: "user",
    content: [
      {
        type: "input_text",
        text: '<task-notification>\n<task-id>bx9</task-id>\n<status>completed</status>\n<summary>Background command "Run triage" completed (exit code 0)</summary>\n</task-notification>',
      },
    ],
    is_meta: true,
  },
  {
    id: "a2",
    response_id: "resp_claude_2c3a4249d77070058649dbd822dcaf79",
    type: "message",
    status: "completed",
    role: "assistant",
    content: [
      {
        type: "output_text",
        text: "The CLI and its tests are done.",
      },
    ],
    model: "Claude",
  },
] as unknown as ConversationItem[];
