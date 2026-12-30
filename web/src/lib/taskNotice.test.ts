import { describe, expect, it } from "vitest";

import { itemsToBlocks } from "./itemsToBlocks";
import { buildBubbles } from "./renderItems";
import { parseEvent } from "./sse";
import {
  BUDGET_STOP_NOTICE_EVENT_TYPE,
  readTaskNotice,
  resolveStuckNotices,
  splitTaskReferences,
  STUCK_PAUSED_RESOLUTION,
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

  it("reads a budget stop notice as a notice", () => {
    const text = "Daily check stopped: the model's budget (gpt-x) is used up.";
    expect(
      readTaskNotice({
        ...NOTICE_ITEM,
        event_type: BUDGET_STOP_NOTICE_EVENT_TYPE,
        resource: { text },
      }),
    ).toEqual({ text });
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
    expect(readTaskNotice(OUTCOME_ITEM)).toEqual({
      text: OUTCOME,
      outcome: "done",
      ticketId: "ticket_1",
    });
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
        outcome: "done",
        ticketId: "ticket_1",
      },
    ]);
  });
});

describe("a done line with the task's whole result", () => {
  const DETAIL = "## What changed\n\n- Each writer gets **its own folder**.\n- Uploads retry.";
  const ITEM = {
    ...NOTICE_ITEM,
    event_type: TASK_OUTCOME_EVENT_TYPE,
    resource: {
      text: "T-12 is done: What changed Each writer gets its own folder…",
      outcome: "done",
      detail: DETAIL,
    },
  };

  it("carries the result to the line's bubble, persisted or live", () => {
    expect(readTaskNotice(ITEM)).toMatchObject({ detail: DETAIL });
    const persisted = buildBubbles(itemsToBlocks([ITEM as unknown as ConversationItem]), null);
    expect(persisted).toEqual([expect.objectContaining({ kind: "task_notice", detail: DETAIL })]);
    expect(parseEvent("response.output_item.done", { item: ITEM })).toMatchObject({
      type: "task_notice",
      detail: DETAIL,
    });
  });

  it("reads no result on a line without one", () => {
    expect(
      readTaskNotice({ ...ITEM, resource: { ...ITEM.resource, detail: " " } }),
    ).not.toHaveProperty("detail");
  });
});

describe("a stuck line the spend limit settles", () => {
  const STUCK = "T-6 is stuck: Work on it hasn't started after 9 min.";
  const PAUSED =
    "T-6 is paused: Auto J reached its $1 monthly limit. Raise the limit, or it waits until next month.";
  const line = (id: string, text: string, outcome: string, ticket = "ticket_6") => ({
    id,
    type: "resource_event",
    response_id: `task_outcome_${id}`,
    event_type: TASK_OUTCOME_EVENT_TYPE,
    resource_id: ticket,
    resource_type: "ticket",
    resource: { text, outcome },
  });
  const REPLY = {
    id: "reply",
    type: "message",
    role: "assistant",
    response_id: "resp_reply",
    content: [{ type: "output_text", text: "Should I try the task again?" }],
  };
  const notices = (items: Record<string, unknown>[]) =>
    buildBubbles(itemsToBlocks(items as unknown as ConversationItem[]), null).filter(
      (bubble) => bubble.kind === "task_notice",
    );

  it("keeps the stuck line in place and marks it resolved once the paused line follows", () => {
    const bubbles = notices([
      line("stuck", STUCK, "stuck"),
      REPLY,
      line("paused", PAUSED, "paused"),
    ]);
    expect(bubbles).toEqual([
      expect.objectContaining({
        itemId: "stuck",
        text: STUCK,
        resolved: STUCK_PAUSED_RESOLUTION,
      }),
      expect.objectContaining({ itemId: "paused", text: PAUSED }),
    ]);
  });

  it("leaves a stuck line open with no paused line, or one for another task", () => {
    expect(notices([line("stuck", STUCK, "stuck")])[0]).not.toHaveProperty("resolved");
    expect(
      notices([line("stuck", STUCK, "stuck"), line("paused", PAUSED, "paused", "ticket_7")])[0],
    ).not.toHaveProperty("resolved");
  });

  it("doesn't settle a stuck line posted after the paused one", () => {
    const bubbles = notices([line("paused", PAUSED, "paused"), line("stuck", STUCK, "stuck")]);
    expect(bubbles[1]).toMatchObject({ itemId: "stuck" });
    expect(bubbles[1]).not.toHaveProperty("resolved");
  });

  it("settles only the stuck line just before the paused one", () => {
    const bubbles = notices([
      line("stuck-1", STUCK, "stuck"),
      line("stuck-2", "T-6 is stuck: Work on it hasn't started after 20 min.", "stuck"),
      line("paused", PAUSED, "paused"),
      line("stuck-3", "T-6 is stuck: Work on it hasn't started after 40 min.", "stuck"),
    ]);
    expect(bubbles.map((bubble) => (bubble as { resolved?: string }).resolved)).toEqual([
      undefined,
      STUCK_PAUSED_RESOLUTION,
      undefined,
      undefined,
    ]);
  });

  it("resolves it live too: the stream carries the outcome and task", () => {
    expect(
      parseEvent("response.output_item.done", { item: line("paused", PAUSED, "paused") }),
    ).toMatchObject({ type: "task_notice", outcome: "paused", ticketId: "ticket_6" });
  });

  it("returns the same array when nothing needs settling", () => {
    const entries = [{ kind: "task_notice", outcome: "done", ticketId: "ticket_6" }];
    expect(resolveStuckNotices(entries)).toBe(entries);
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
