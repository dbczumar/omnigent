import { describe, expect, it } from "vitest";

import { itemsToBlocks } from "./itemsToBlocks";
import { buildBubbles } from "./renderItems";
import { parseEvent } from "./sse";
import {
  readTaskNotice,
  splitTaskReferences,
  TASK_OUTCOME_EVENT_TYPE,
  TASK_VISIBILITY_NOTICE_EVENT_TYPE,
} from "./taskNotice";
import type { ConversationItem } from "./conversationItems";

const TEXT = "This agent's Managers can see every task it works on, including this one.";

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

describe("task outcome lines", () => {
  const OUTCOME = "T-12 is done: Shipped the export fix.";
  const OUTCOME_ITEM = {
    ...NOTICE_ITEM,
    event_type: TASK_OUTCOME_EVENT_TYPE,
    resource: { text: OUTCOME, outcome: "done" },
  };

  it("reads a task outcome line as a notice", () => {
    expect(readTaskNotice(OUTCOME_ITEM)).toEqual({ text: OUTCOME });
  });

  it("splits a line into text and task references to link", () => {
    expect(splitTaskReferences(OUTCOME)).toEqual([
      { reference: "T-12", at: 0 },
      " is done: Shipped the export fix.",
    ]);
    expect(splitTaskReferences("T-14 (part of T-12) is stuck.")).toEqual([
      { reference: "T-14", at: 0 },
      " (part of ",
      { reference: "T-12", at: 14 },
      ") is stuck.",
    ]);
    expect(splitTaskReferences("No tasks here, T-0 or T-1234x.")).toEqual([
      "No tasks here, T-0 or T-1234x.",
    ]);
  });

  it("maps a persisted outcome line to a task_notice bubble", () => {
    expect(itemsToBlocks([OUTCOME_ITEM as unknown as ConversationItem])).toEqual([
      {
        type: "task_notice",
        ctx: expect.objectContaining({ itemId: "item_notice" }),
        text: OUTCOME,
      },
    ]);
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
