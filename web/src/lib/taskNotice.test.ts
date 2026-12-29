import { describe, expect, it } from "vitest";

import { itemsToBlocks } from "./itemsToBlocks";
import { buildBubbles } from "./renderItems";
import { parseEvent } from "./sse";
import { readTaskNotice, TASK_VISIBILITY_NOTICE_EVENT_TYPE } from "./taskNotice";
import type { ConversationItem } from "./conversationItems";

const TEXT = "This agent's Managers can see every task on its board, including this one.";

const NOTICE_ITEM = {
  id: "item_notice",
  type: "resource_event",
  response_id: "task_notice_abc",
  event_type: TASK_VISIBILITY_NOTICE_EVENT_TYPE,
  resource_id: "ticket_1",
  resource_type: "ticket",
  resource: { text: TEXT },
};

describe("readTaskNotice", () => {
  it("reads the text of a notice item", () => {
    expect(readTaskNotice(NOTICE_ITEM)).toEqual({ text: TEXT });
  });

  it("ignores other resource events and a blank notice", () => {
    expect(readTaskNotice({ ...NOTICE_ITEM, event_type: "session.harness.switched" })).toBeNull();
    expect(readTaskNotice({ ...NOTICE_ITEM, resource: { text: " " } })).toBeNull();
    expect(readTaskNotice({ ...NOTICE_ITEM, type: "message" })).toBeNull();
  });
});

describe("task notice in the thread", () => {
  it("maps a persisted notice to a standalone task_notice bubble", () => {
    const blocks = itemsToBlocks([NOTICE_ITEM as unknown as ConversationItem]);
    expect(blocks).toEqual([
      {
        type: "task_notice",
        ctx: expect.objectContaining({ itemId: "item_notice", responseId: "task_notice_abc" }),
        text: TEXT,
      },
    ]);
    expect(buildBubbles(blocks, null)).toEqual([
      { kind: "task_notice", itemId: "item_notice", text: TEXT },
    ]);
  });

  it("parses a live notice item into a task_notice event", () => {
    expect(parseEvent("response.output_item.done", { item: NOTICE_ITEM })).toEqual({
      type: "task_notice",
      text: TEXT,
      itemId: "item_notice",
      responseId: "task_notice_abc",
    });
  });
});
