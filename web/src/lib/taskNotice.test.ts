import { describe, expect, it } from "vitest";

import { itemsToBlocks } from "./itemsToBlocks";
import { buildBubbles, createBubbleCache } from "./renderItems";
import { parseEvent } from "./sse";
import {
  BUDGET_STOP_NOTICE_EVENT_TYPE,
  foldAnsweredCards,
  readTaskNotice,
  resolveStuckNotices,
  splitTaskReferences,
  STUCK_PAUSED_RESOLUTION,
  TASK_OUTCOME_EVENT_TYPE,
  TASK_PROGRESS_EVENT_TYPE,
  TASK_RECORDING_EVENT_TYPE,
  TASK_RECORDING_SETTLED_EVENT_TYPE,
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

describe("a progress card", () => {
  const CARD_ITEM = {
    id: "item_card",
    type: "resource_event",
    response_id: "task_progress_abc",
    event_type: TASK_PROGRESS_EVENT_TYPE,
    resource_id: "ticket_9",
    resource_type: "ticket",
    resource: {
      text: "Ship the export: 1 of 2 done. Next: Tag the release.",
      card: {
        ticket_id: "ticket_9",
        number: 9,
        title: "Ship the export",
        state: "progress",
        done: 1,
        total: 2,
        finished: ["Merge the fix"],
        planned: [],
        take: "Merged; the export is faster.",
        next: "Tag the release",
        questions: 1,
        posted_at: 1798675066,
      },
    },
  };
  const CARD = {
    ticketId: "ticket_9",
    number: 9,
    title: "Ship the export",
    state: "progress",
    done: 1,
    total: 2,
    finished: ["Merge the fix"],
    planned: [],
    take: "Merged; the export is faster.",
    next: "Tag the release",
    questions: 1,
    postedAt: 1798675066,
  };

  it("reads the card the server filled in", () => {
    expect(readTaskNotice(CARD_ITEM)).toEqual({ text: CARD_ITEM.resource.text, card: CARD });
  });

  it("drops a malformed card and keeps the line", () => {
    const item = { ...CARD_ITEM, resource: { text: "Ship it", card: { state: "later" } } };
    expect(readTaskNotice(item)).toEqual({ text: "Ship it" });
  });

  it("carries the card persisted and live", () => {
    const [bubble] = buildBubbles(itemsToBlocks([CARD_ITEM as unknown as ConversationItem]), null);
    expect(bubble).toMatchObject({ kind: "task_notice", card: CARD });
    expect(parseEvent("response.output_item.done", { item: CARD_ITEM })).toMatchObject({
      type: "task_notice",
      card: CARD,
    });
  });
});

describe("a new task's card", () => {
  const newItem = (id: string, planned: string[]) => ({
    id,
    type: "resource_event",
    response_id: `task_progress_${id}`,
    event_type: TASK_PROGRESS_EVENT_TYPE,
    resource_id: "ticket_9",
    resource_type: "ticket",
    resource: {
      text: "Ship the export: New.",
      card: {
        ticket_id: "ticket_9",
        number: 9,
        title: "Ship the export",
        state: "new",
        done: 0,
        total: planned.length,
        planned,
        questions: 0,
      },
    },
  });

  it("shows the plan filed since on the first New card, and folds the later ones", () => {
    const bubbles = buildBubbles(
      itemsToBlocks([
        newItem("n", []),
        newItem("n2", ["Merge the fix"]),
        newItem("n3", ["Merge the fix", "Tag the release"]),
      ] as unknown as ConversationItem[]),
      null,
    ).filter((bubble) => bubble.kind === "task_notice");
    expect(bubbles).toEqual([
      expect.objectContaining({
        itemId: "n",
        card: expect.objectContaining({ total: 2, planned: ["Merge the fix", "Tag the release"] }),
      }),
      expect.objectContaining({ itemId: "n2", folded: true }),
      expect.objectContaining({ itemId: "n3", folded: true }),
    ]);
    expect(bubbles[0]).not.toHaveProperty("folded");
  });

  it("folds a task's New card away once its Done card follows, and keeps the Done card", () => {
    const done = {
      id: "d",
      type: "resource_event",
      response_id: "task_outcome_d",
      event_type: TASK_OUTCOME_EVENT_TYPE,
      resource_id: "ticket_9",
      resource_type: "ticket",
      resource: {
        text: "T-9 is done.",
        outcome: "done",
        card: {
          ticket_id: "ticket_9",
          number: 9,
          title: "Ship the export",
          state: "done",
          done: 1,
          total: 1,
          finished: ["Tag the release"],
          planned: [],
          take: "",
          next: null,
          questions: 0,
          done_ids: ["ticket_10"],
        },
      },
    };
    const bubbles = buildBubbles(
      itemsToBlocks([newItem("n", ["Tag the release"]), done] as unknown as ConversationItem[]),
      null,
    ).filter((bubble) => bubble.kind === "task_notice");
    expect(bubbles).toEqual([
      expect.objectContaining({ itemId: "n", folded: true }),
      expect.objectContaining({ itemId: "d", card: expect.objectContaining({ state: "done" }) }),
    ]);
    expect(bubbles[1]).not.toHaveProperty("folded");
  });

  it("shows a task's Done in its agent's own final words, where the Done was posted", () => {
    const doneItem = (
      id: string,
      text: string,
      detail: string,
      extra: object,
      postedAt: number,
    ) => ({
      id,
      type: "resource_event",
      response_id: `task_outcome_${id}`,
      event_type: TASK_OUTCOME_EVENT_TYPE,
      resource_id: "ticket_9",
      resource_type: "ticket",
      resource: {
        text,
        outcome: "done",
        detail,
        ...extra,
        card: {
          ticket_id: "ticket_9",
          number: 9,
          title: "Ship the export",
          state: "done",
          done: 1,
          total: 1,
          finished: ["Tag the release"],
          planned: [],
          take: text,
          next: null,
          questions: 0,
          done_ids: ["ticket_10"],
          posted_at: postedAt,
        },
      },
    });
    const bubbles = buildBubbles(
      itemsToBlocks([
        doneItem("d", "T-9 is done: the copy.", "The copy of the result.", {}, 100),
        doneItem(
          "r",
          "T-9 is done: the agent's words.",
          "The agent's own words.",
          { rewrites: true },
          116,
        ),
      ] as unknown as ConversationItem[]),
      null,
    ).filter((bubble) => bubble.kind === "task_notice");
    expect(bubbles).toEqual([
      expect.objectContaining({
        itemId: "d",
        text: "T-9 is done: the agent's words.",
        detail: "The agent's own words.",
        card: expect.objectContaining({ take: "T-9 is done: the agent's words.", postedAt: 100 }),
      }),
      expect.objectContaining({ itemId: "r", folded: true }),
    ]);
    expect(bubbles[0]).not.toHaveProperty("folded");
  });

  it("shows a rewritten Done as is when the Done it rewrites isn't loaded", () => {
    expect(
      readTaskNotice({
        type: "resource_event",
        event_type: TASK_OUTCOME_EVENT_TYPE,
        resource_id: "ticket_9",
        resource_type: "ticket",
        resource: { text: "T-9 is done: the agent's words.", outcome: "done", rewrites: true },
      }),
    ).toEqual(expect.objectContaining({ ticketId: "ticket_9", outcome: "done", rewrites: true }));
    const bubbles = buildBubbles(
      itemsToBlocks([
        {
          id: "r",
          type: "resource_event",
          response_id: "task_outcome_r",
          event_type: TASK_OUTCOME_EVENT_TYPE,
          resource_id: "ticket_9",
          resource_type: "ticket",
          resource: { text: "T-9 is done: the agent's words.", outcome: "done", rewrites: true },
        },
      ] as unknown as ConversationItem[]),
      null,
    ).filter((bubble) => bubble.kind === "task_notice");
    expect(bubbles).toEqual([expect.objectContaining({ itemId: "r" })]);
    expect(bubbles[0]).not.toHaveProperty("folded");
  });
});

describe("a question's card", () => {
  const ASK = {
    key: "ticket_10:4",
    ticket_id: "ticket_10",
    project_id: "project_1",
    title: "Merge the fix",
    reason: "question",
    question: "Which profile should I use?",
    options: [],
    needs_human: "Which profile should I use?",
  };
  const cardItem = (id: string, state: string, ask: Record<string, unknown>) => ({
    id,
    type: "resource_event",
    response_id: `task_progress_${id}`,
    event_type: TASK_PROGRESS_EVENT_TYPE,
    resource_id: "ticket_9",
    resource_type: "ticket",
    resource: {
      text: "Ship the export: Waiting on you.",
      card: {
        ticket_id: "ticket_9",
        number: 9,
        title: "Ship the export",
        state,
        done: 0,
        total: 2,
        questions: 1,
        ask,
      },
    },
  });
  const REPLY = {
    id: "reply",
    type: "message",
    role: "assistant",
    response_id: "resp_reply",
    content: [{ type: "output_text", text: "On it." }],
  };
  const notices = (items: Record<string, unknown>[]) =>
    buildBubbles(itemsToBlocks(items as unknown as ConversationItem[]), null).filter(
      (bubble) => bubble.kind === "task_notice",
    );

  it("reads the question, and drops a question's card that has none", () => {
    expect(readTaskNotice(cardItem("w", "waiting", ASK))?.card?.ask).toEqual({
      key: "ticket_10:4",
      ticketId: "ticket_10",
      projectId: "project_1",
      title: "Merge the fix",
      reason: "question",
      question: "Which profile should I use?",
      options: [],
      needsHuman: "Which profile should I use?",
    });
    expect(readTaskNotice(cardItem("w", "waiting", {}))?.card).toBeUndefined();
  });

  it("turns the Waiting card Answered in place and folds the answer's item into it", () => {
    const bubbles = notices([
      cardItem("w", "waiting", ASK),
      REPLY,
      cardItem("a", "answered", { ...ASK, answer: "Use staging", answered_by_you: true }),
    ]);
    expect(bubbles).toEqual([
      expect.objectContaining({
        itemId: "w",
        card: expect.objectContaining({
          state: "answered",
          ask: expect.objectContaining({ answer: "Use staging", answeredByYou: true }),
        }),
      }),
      expect.objectContaining({ itemId: "a", folded: true }),
    ]);
    expect(bubbles[0]).not.toHaveProperty("folded");
  });

  it("leaves another question's card, and an answer whose card isn't loaded, as they are", () => {
    const bubbles = notices([
      cardItem("w", "waiting", { ...ASK, key: "ticket_10:9" }),
      cardItem("a", "answered", { ...ASK, answer: "Use staging" }),
    ]);
    expect(
      bubbles.map((bubble) => [
        (bubble as { card?: { state: string } }).card?.state,
        (bubble as { folded?: boolean }).folded,
      ]),
    ).toEqual([
      ["waiting", undefined],
      ["answered", undefined],
    ]);
  });

  it("shows one card for a question posted twice, and retires it when nothing answered", () => {
    const bubbles = notices([
      cardItem("w", "waiting", ASK),
      cardItem("w2", "waiting", ASK),
      cardItem("w3", "waiting", ASK),
      cardItem("r", "retired", ASK),
    ]);
    expect(
      bubbles.map((bubble) => [
        (bubble as { itemId?: string }).itemId,
        (bubble as { card?: { state: string } }).card?.state,
        (bubble as { folded?: boolean }).folded,
      ]),
    ).toEqual([
      ["w", "retired", undefined],
      ["w2", "waiting", true],
      ["w3", "waiting", true],
      ["r", "retired", true],
    ]);
  });

  it("folds a question put in place of the open one into its card, showing the new question", () => {
    const REPLACING = {
      ...ASK,
      key: "ticket_10:6",
      question: "Which branch should I use?",
      needs_human: "Which branch should I use?",
    };
    const bubbles = notices([cardItem("w", "waiting", ASK), cardItem("w2", "waiting", REPLACING)]);
    expect(bubbles).toEqual([
      expect.objectContaining({
        itemId: "w",
        card: expect.objectContaining({
          state: "waiting",
          ask: expect.objectContaining({
            key: "ticket_10:6",
            question: "Which branch should I use?",
          }),
        }),
      }),
      expect.objectContaining({ itemId: "w2", folded: true }),
    ]);
    expect(bubbles[0]).not.toHaveProperty("folded");
  });

  it("gives an answered question asked again a fresh card", () => {
    const AGAIN = { ...ASK, key: "ticket_10:9" };
    const bubbles = notices([
      cardItem("w", "waiting", ASK),
      cardItem("a", "answered", { ...ASK, answer: "Use staging", answered_by_you: true }),
      cardItem("w3", "waiting", AGAIN),
    ]);
    expect(
      bubbles.map((bubble) => [
        (bubble as { itemId?: string }).itemId,
        (bubble as { card?: { state: string } }).card?.state,
        (bubble as { folded?: boolean }).folded,
      ]),
    ).toEqual([
      ["w", "answered", undefined],
      ["a", "answered", true],
      ["w3", "waiting", undefined],
    ]);
  });

  it("keeps two sub-tasks' questions in two cards, each answer in its own", () => {
    const OTHER = {
      ...ASK,
      key: "ticket_11:5",
      ticket_id: "ticket_11",
      title: "Write the tests",
      question: "Which test framework?",
      needs_human: "Which test framework?",
    };
    const bubbles = notices([
      cardItem("w", "waiting", ASK),
      cardItem("wb", "waiting", OTHER),
      cardItem("ab", "answered", { ...OTHER, answer: "Vitest", answered_by_you: true }),
    ]);
    expect(
      bubbles.map((bubble) => [
        (bubble as { itemId?: string }).itemId,
        (bubble as { card?: { state: string } }).card?.state,
        (bubble as { folded?: boolean }).folded,
      ]),
    ).toEqual([
      ["w", "waiting", undefined],
      ["wb", "answered", undefined],
      ["ab", "answered", true],
    ]);
  });

  it("shows one answered card when the question a replacement took the place of is settled", () => {
    const REPLACING = {
      ...ASK,
      key: "ticket_10:6",
      question: "Which branch should I use?",
      needs_human: "Which branch should I use?",
    };
    const bubbles = notices([
      cardItem("w", "waiting", ASK),
      cardItem("w2", "waiting", REPLACING),
      cardItem("a", "answered", { ...REPLACING, answer: "main", answered_by_you: true }),
    ]);
    expect(bubbles).toEqual([
      expect.objectContaining({
        itemId: "w",
        card: expect.objectContaining({ state: "answered" }),
      }),
      expect.objectContaining({ itemId: "w2", folded: true }),
      expect.objectContaining({ itemId: "a", folded: true }),
    ]);
    expect(bubbles[0]).not.toHaveProperty("folded");
  });

  it("ends the card on the live question's verdict when the replaced cards settle first", () => {
    const REPLACING = { ...ASK, key: "ticket_10:6", question: "Which branch should I use?" };
    const bubbles = notices([
      cardItem("w", "waiting", ASK),
      cardItem("w2", "waiting", REPLACING),
      cardItem("r", "retired", ASK),
      cardItem("a", "answered", { ...REPLACING, answer: "main", answered_by_you: true }),
    ]);
    expect(
      bubbles.map((bubble) => [
        (bubble as { itemId?: string }).itemId,
        (bubble as { card?: { state: string } }).card?.state,
        (bubble as { folded?: boolean }).folded,
      ]),
    ).toEqual([
      ["w", "answered", undefined],
      ["w2", "waiting", true],
      ["r", "retired", true],
      ["a", "answered", true],
    ]);
  });

  it("folds a settled item for an earlier question of a deployed card into it too", () => {
    const REPLACING = { ...ASK, key: "ticket_10:6", question: "Which branch should I use?" };
    const bubbles = notices([
      cardItem("w", "waiting", ASK),
      cardItem("w2", "waiting", REPLACING),
      cardItem("a", "answered", { ...ASK, answer: "Use staging", answered_by_you: true }),
    ]);
    expect(
      bubbles.map((bubble) => [
        (bubble as { itemId?: string }).itemId,
        (bubble as { card?: { state: string } }).card?.state,
        (bubble as { folded?: boolean }).folded,
      ]),
    ).toEqual([
      ["w", "answered", undefined],
      ["w2", "waiting", true],
      ["a", "answered", true],
    ]);
  });

  it("settles the same way again over cards it already settled", () => {
    const once = foldAnsweredCards(
      notices([cardItem("w", "waiting", ASK), cardItem("a", "answered", ASK)]),
    );
    expect(
      foldAnsweredCards(once).map((bubble) => (bubble as { folded?: boolean }).folded),
    ).toEqual([undefined, true]);
  });

  it("shows a New card's time from its first post, and none when that post had none", () => {
    const newCard = (id: string, postedAt?: number) => ({
      id,
      type: "resource_event",
      response_id: `task_progress_${id}`,
      event_type: TASK_PROGRESS_EVENT_TYPE,
      resource_id: "ticket_9",
      resource_type: "ticket",
      resource: {
        text: "Ship the export: New, 0 of 2 done.",
        card: {
          ticket_id: "ticket_9",
          number: 9,
          title: "Ship the export",
          state: "new",
          done: 0,
          total: 2,
          planned: ["Merge the fix", "Tag the release"],
          ...(postedAt === undefined ? {} : { posted_at: postedAt }),
        },
      },
    });
    const timed = notices([newCard("first", 1798675066), newCard("later", 1798676000)]);
    expect(timed[0]).toMatchObject({ itemId: "first", card: { postedAt: 1798675066 } });
    expect(timed[1]).toMatchObject({ itemId: "later", folded: true });
    const untimed = notices([newCard("first"), newCard("later", 1798676000)]);
    expect(untimed[0]).toMatchObject({ itemId: "first", card: { postedAt: null } });
  });
});

describe("a task's recording line", () => {
  const LINE = "On it: recording \u201cShip the export\u201d\u2026";
  const line = {
    id: "line",
    type: "resource_event",
    response_id: "task_notice_line",
    event_type: TASK_RECORDING_EVENT_TYPE,
    resource_id: "rec_1",
    resource_type: "task_recording",
    resource: { text: LINE },
  };
  const settled = (ticketId: string | null) => ({
    id: "settled",
    type: "resource_event",
    response_id: "task_notice_settled",
    event_type: TASK_RECORDING_SETTLED_EVENT_TYPE,
    resource_id: "rec_1",
    resource_type: "task_recording",
    resource: { ticket_id: ticketId },
  });
  const reply = {
    id: "reply",
    type: "message",
    response_id: "turn_1",
    role: "assistant",
    model: "omni",
    content: [{ type: "output_text", text: "I've added it to your tasks." }],
  };
  const newCard = {
    id: "card",
    type: "resource_event",
    response_id: "task_progress_card",
    event_type: TASK_PROGRESS_EVENT_TYPE,
    resource_id: "ticket_9",
    resource_type: "ticket",
    resource: {
      text: "Ship the export: New.",
      card: {
        ticket_id: "ticket_9",
        number: 9,
        title: "Ship the export",
        state: "new",
        done: 0,
        total: 1,
        planned: ["Tag the release"],
        questions: 0,
      },
    },
  };
  const notices = (items: unknown[]) =>
    buildBubbles(itemsToBlocks(items as ConversationItem[]), null).filter(
      (bubble) => bubble.kind !== "assistant",
    );

  it("reads the line and its settling item", () => {
    expect(readTaskNotice(line)).toEqual({ text: LINE, recording: { id: "rec_1" } });
    expect(readTaskNotice(settled("ticket_9"))).toEqual({
      text: "",
      recording: { id: "rec_1", settles: true, ticketId: "ticket_9" },
    });
    expect(readTaskNotice({ ...line, resource_id: "" })).toBeNull();
  });

  it("parses a live line, so it shows while the record call runs", () => {
    expect(parseEvent("response.output_item.done", { item: line })).toEqual({
      type: "task_notice",
      text: LINE,
      recording: { id: "rec_1" },
      itemId: "line",
      responseId: "task_notice_line",
    });
    expect(notices([line])).toEqual([
      expect.objectContaining({ itemId: "line", text: LINE, recording: { id: "rec_1" } }),
    ]);
    expect(notices([line])[0]).not.toHaveProperty("folded");
  });

  it("gives way to the task's New card, in the line's place, however late the card comes", () => {
    const bubbles = notices([line, settled("ticket_9"), reply, newCard]);
    expect(bubbles).toEqual([
      expect.objectContaining({
        itemId: "line",
        folded: false,
        card: expect.objectContaining({ ticketId: "ticket_9", state: "new" }),
      }),
      expect.objectContaining({ itemId: "settled", folded: true }),
      expect.objectContaining({ itemId: "card", folded: true }),
    ]);
  });

  it("folds away once its call ends with no card, or files nothing", () => {
    for (const ticket of ["ticket_9", null]) {
      expect(notices([line, settled(ticket), reply])).toEqual([
        expect.objectContaining({ itemId: "line", folded: true }),
        expect.objectContaining({ itemId: "settled", folded: true }),
      ]);
    }
  });

  const cardWith = (id: string, state: string, planned: string[]) => ({
    ...newCard,
    id,
    resource: { ...newCard.resource, card: { ...newCard.resource.card, state, planned } },
  });

  it("takes the place of a New card posted before its call ended, and keeps its updates", () => {
    const replanned = cardWith("card_2", "new", ["Tag the release", "Write the notes"]);
    const bubbles = notices([line, newCard, settled("ticket_9"), reply, replanned]);
    const shown = bubbles.filter((bubble) => !("folded" in bubble && bubble.folded));
    expect(shown).toEqual([
      expect.objectContaining({
        itemId: "line",
        card: expect.objectContaining({ planned: ["Tag the release", "Write the notes"] }),
      }),
    ]);
  });

  it("moves only the task's next card, so a reopened task's New card shows", () => {
    const done = cardWith("card_done", "done", ["Tag the release"]);
    const reopened = cardWith("card_reopened", "new", ["Fix the export"]);
    const bubbles = notices([line, settled("ticket_9"), done, reopened]);
    expect(bubbles.find((bubble) => "itemId" in bubble && bubble.itemId === "line")).toEqual(
      expect.objectContaining({ folded: true }),
    );
    expect(
      bubbles.filter(
        (bubble) =>
          !("folded" in bubble && bubble.folded) &&
          "card" in bubble &&
          bubble.card?.planned?.[0] === "Fix the export",
      ),
    ).toHaveLength(1);
  });

  it("leaves another task's New card where it was posted", () => {
    const other = {
      ...newCard,
      resource: {
        ...newCard.resource,
        card: { ...newCard.resource.card, ticket_id: "ticket_8" },
      },
    };
    expect(notices([line, settled("ticket_9"), other])).toEqual([
      expect.objectContaining({ itemId: "line", folded: true }),
      expect.objectContaining({ itemId: "settled", folded: true }),
      expect.objectContaining({
        itemId: "card",
        card: expect.objectContaining({ ticketId: "ticket_8" }),
      }),
    ]);
  });

  describe("for a hand-off", () => {
    const HANDING = "Handing \u201cShip the export\u201d to Release desk\u2026";
    const handing = { ...line, resource: { text: HANDING, hand_off: true } };
    const question = {
      id: "ask",
      response_id: "resp_ask",
      type: "message",
      role: "user",
      status: "completed",
      content: [{ type: "input_text", text: "Ship the export with Release desk." }],
    };
    const next = { ...question, id: "next", response_id: "resp_next" };
    // Every bubble that shows, in order, with the card named by its task.
    const shown = (items: unknown[]) =>
      buildBubbles(itemsToBlocks(items as ConversationItem[]), null)
        .filter((bubble) => !("folded" in bubble && bubble.folded))
        .map((bubble) =>
          bubble.kind === "task_notice" && bubble.card
            ? `card:${bubble.card.ticketId}`
            : bubble.kind,
        );

    it("reads the line's mark", () => {
      expect(readTaskNotice(handing)).toEqual({
        text: HANDING,
        recording: { id: "rec_1", handOff: true },
      });
    });

    it("shows the New card below the reply that announces it, however late the card comes", () => {
      expect(shown([question, handing, settled("ticket_9"), reply, newCard])).toEqual([
        "user",
        "assistant",
        "card:ticket_9",
      ]);
      // Posted after the next message too: it stays where it was posted.
      expect(shown([question, handing, settled("ticket_9"), reply, next, newCard])).toEqual([
        "user",
        "assistant",
        "user",
        "card:ticket_9",
      ]);
    });

    it("moves a New card posted before the reply to just below it", () => {
      for (const items of [
        [question, handing, newCard, settled("ticket_9"), reply, next],
        [question, handing, settled("ticket_9"), newCard, reply, next],
      ]) {
        expect(shown(items)).toEqual(["user", "assistant", "card:ticket_9", "user"]);
      }
    });

    it("shows the card where it was posted until the reply arrives", () => {
      expect(shown([question, handing, newCard, settled("ticket_9")])).toEqual([
        "user",
        "card:ticket_9",
      ]);
    });

    it("keeps the cards' order when two hand-offs come before one reply", () => {
      const second = (item: Record<string, unknown>, id: string) => ({
        ...item,
        id: `${item.id}_2`,
        resource_id: id,
      });
      const handing2 = second(handing, "rec_2");
      const settled2 = {
        ...second(settled("ticket_8"), "rec_2"),
        resource: { ticket_id: "ticket_8" },
      };
      const card8 = {
        ...newCard,
        id: "card_8",
        resource_id: "ticket_8",
        resource: {
          ...newCard.resource,
          card: { ...newCard.resource.card, ticket_id: "ticket_8", number: 8 },
        },
      };
      expect(
        shown([question, handing, settled("ticket_9"), handing2, settled2, newCard, card8, reply]),
      ).toEqual(["user", "assistant", "card:ticket_9", "card:ticket_8"]);
    });

    it("places the card the same way when the chat is built a block at a time", () => {
      const items = [question, handing, newCard, settled("ticket_9"), reply, next];
      const blocks = itemsToBlocks(items as ConversationItem[]);
      const cache = createBubbleCache();
      const order = (bubbles: ReturnType<typeof buildBubbles>) =>
        bubbles
          .filter((bubble) => !("folded" in bubble && bubble.folded))
          .map((b) => ("itemId" in b ? b.itemId : b.kind));
      let built = buildBubbles(blocks.slice(0, 1), null, cache);
      for (let end = 2; end <= blocks.length; end++) {
        built = buildBubbles(end < blocks.length ? blocks.slice(0, end) : blocks, null, cache);
        expect(order(built)).toEqual(order(buildBubbles(blocks.slice(0, end), null)));
      }
      expect(shown(items)).toEqual(["user", "assistant", "card:ticket_9", "user"]);
      // Unchanged input hands back the same array.
      expect(buildBubbles(blocks, null, cache)).toBe(built);
    });

    it("leaves a kept task's card in its line's place, above the reply", () => {
      expect(shown([question, line, settled("ticket_9"), reply, newCard])).toEqual([
        "user",
        "card:ticket_9",
        "assistant",
      ]);
    });
  });
});
