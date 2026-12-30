import type * as UseChildSessionsModule from "@/hooks/useChildSessions";
import type * as UseSessionJournalModule from "@/hooks/useSessionJournal";
import type * as CapabilitiesModule from "@/lib/CapabilitiesContext";

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useChildSessions } from "@/hooks/useChildSessions";
import { useSessionJournal } from "@/hooks/useSessionJournal";
import type { AnyBlock } from "@/lib/blocks";
import { useServerInfo } from "@/lib/CapabilitiesContext";
import { taskPreviewText, type JournalEntry } from "@/lib/sessionJournal";
import { conversationRegistry } from "@/store/conversationRegistry";
import { journalEntry, journalPlan } from "@/test/journalFixtures";
import { useSessionTasks } from "./useSessionTasks";

vi.mock("@/hooks/useChildSessions", async (importOriginal) => ({
  ...(await importOriginal<typeof UseChildSessionsModule>()),
  useChildSessions: vi.fn(),
}));
vi.mock("@/hooks/useSessionJournal", async (importOriginal) => ({
  ...(await importOriginal<typeof UseSessionJournalModule>()),
  useSessionJournal: vi.fn(),
}));
vi.mock("@/lib/CapabilitiesContext", async (importOriginal) => ({
  ...(await importOriginal<typeof CapabilitiesModule>()),
  useServerInfo: vi.fn(),
}));

const ctx = { agent: null, depth: 0, turn: 0, timestamp: 0, responseId: "turn", itemId: "i" };
const marker = {
  type: "native_tool",
  ctx,
  toolType: "subagent_activity",
  label: "Finished Ship it",
  data: {
    type: "resource_event",
    event_type: "session.journal.task",
    resource_type: "journal",
    resource_id: "task-2",
    resource: { name: "Ship it", status: "done", native: true },
  },
} as unknown as AnyBlock;
const said = { type: "user_message", ctx, content: [] } as unknown as AnyBlock;

beforeEach(() => {
  vi.mocked(useChildSessions).mockReturnValue({ children: [] } as never);
  vi.mocked(useServerInfo).mockReturnValue({
    session_journal: true,
    features: { workflows: true },
  } as never);
});

afterEach(() => conversationRegistry.clear());

function status(position: number, step: string, value: string) {
  return journalEntry(position, {
    kind: "status",
    step,
    scheduled_task_run_id: null,
    content: { status: value, text: null },
  });
}

function finishedEarlier(entries: JournalEntry[], blocks: AnyBlock[]) {
  vi.mocked(useSessionJournal).mockReturnValue({
    entries,
    isLoading: false,
    error: null,
    hasOlder: false,
    loadingOlder: false,
    loadOlder: vi.fn(),
    retry: vi.fn(),
  });
  conversationRegistry
    .acquire("conv")
    .setState({ sessionStatus: "idle", backgroundTaskCount: 0, todos: [], blocks });
  return renderHook(() => useSessionTasks("conv", true)).result.current.finishedEarlier;
}

describe("useSessionTasks finishedEarlier", () => {
  const plan = journalPlan(0, ["a"], ["b"]);

  it("drops a finished plan once the person messages after its last marker", () => {
    const done = [plan, status(1, "a", "done"), status(2, "b", "done")];
    expect(finishedEarlier(done, [marker, said])).toBe(true);
    expect(finishedEarlier(done, [said, marker])).toBe(false);
  });

  it("counts a plan whose last step failed as finished", () => {
    const failed = [plan, status(1, "a", "done"), status(2, "b", "failed")];
    expect(finishedEarlier(failed, [marker, said])).toBe(true);
  });

  it("keeps a plan with a step still to go", () => {
    const open = [plan, status(1, "a", "done"), status(2, "b", "started")];
    expect(finishedEarlier(open, [marker, said])).toBe(false);
  });
});

describe("useSessionTasks paused label", () => {
  const plan = journalPlan(0, ["a"], ["b"]);
  const entries = [plan, status(1, "a", "done"), status(2, "b", "started")];
  const turnStopped = { type: "response_end", ctx, status: "cancelled" } as unknown as AnyBlock;
  const question = {
    type: "elicitation",
    ctx,
    elicitationId: "question-1",
    status: "pending",
    message: "Which one?",
    phase: "workflow_request_input",
    journalStep: "b",
    targetSessionId: null,
  } as unknown as AnyBlock;

  function pausedWith(
    blocks: AnyBlock[],
    run: Record<string, unknown> = {},
    journal: JournalEntry[] = entries,
  ) {
    vi.mocked(useSessionJournal).mockReturnValue({
      entries: journal,
      isLoading: false,
      error: null,
      hasOlder: false,
      loadingOlder: false,
      loadOlder: vi.fn(),
      retry: vi.fn(),
    });
    conversationRegistry
      .acquire("conv")
      .setState({ sessionStatus: "idle", backgroundTaskCount: 0, todos: [], blocks, ...run });
    return renderHook(() => useSessionTasks("conv", true)).result.current.paused;
  }

  it("keeps a turn that really stopped mid-plan at Stopped", () => {
    expect(pausedWith([marker, turnStopped])).toBe("Stopped");
  });

  const livePreview = (interrupted: boolean) =>
    ({
      type: "text_done",
      ctx: { ...ctx, itemId: "live:m1" },
      fullText: "Which one?",
      phase: "final_answer",
      ...(interrupted ? { previewInterrupted: true } : {}),
    }) as unknown as AnyBlock;
  const persistedReply = {
    type: "text_done",
    ctx: { ...ctx, itemId: "msg-1" },
    fullText: "Which one?",
    phase: "final_answer",
  } as unknown as AnyBlock;

  it("never reads Stopped while a live reply settles into the persisted text", () => {
    vi.mocked(useSessionJournal).mockReturnValue({
      entries,
      isLoading: false,
      error: null,
      hasOlder: false,
      loadingOlder: false,
      loadOlder: vi.fn(),
      retry: vi.fn(),
    });
    const state = conversationRegistry.acquire("conv");
    state.setState({
      sessionStatus: "running",
      backgroundTaskCount: 0,
      todos: [],
      blocks: [marker, livePreview(false)],
    });
    const { result } = renderHook(() => useSessionTasks("conv", true));
    const seen: (string | null)[] = [];
    act(() => state.setState({ sessionStatus: "idle" }));
    seen.push(result.current.paused);
    act(() => state.setState({ blocks: [marker, persistedReply] }));
    seen.push(result.current.paused);
    // A reply with no question open leaves the next step to the person, not a wait.
    expect(seen).toEqual([null, null]);
  });

  it("keeps an interrupted live reply at idle Stopped", () => {
    expect(pausedWith([marker, livePreview(true)])).toBe("Stopped");
  });

  it("reads a live reply left on a cancelled turn as Stopped", () => {
    const run = { activeResponse: { state: "cancelled" } };
    expect(pausedWith([marker, livePreview(false)], run)).toBe("Stopped");
  });

  it("reads a live reply left on a failed session as Stopped", () => {
    expect(pausedWith([marker, livePreview(false)], { sessionStatus: "failed" })).toBe("Stopped");
  });

  it("reads a live reply whose turn was named interrupted as Stopped", () => {
    const run = { interruptedResponseIds: ["turn"] };
    expect(pausedWith([marker, livePreview(false)], run)).toBe("Stopped");
  });

  it("still shows Run ended for an automation run left with a live reply", () => {
    const runEntries = [
      plan,
      status(1, "a", "done"),
      journalEntry(2, {
        kind: "status",
        step: "b",
        scheduled_task_run_id: "run-1",
        content: { status: "started", text: null },
      }),
    ];
    const run = { activeResponse: { state: "cancelled" } };
    expect(pausedWith([marker, livePreview(false)], run, runEntries)).toBe("Run ended");
  });

  it("does not let a non-blocking question keep a cancelled turn from Stopped", () => {
    const asyncQuestion = { ...(question as object), isBlocking: false } as unknown as AnyBlock;
    const run = { activeResponse: { state: "cancelled" } };
    expect(pausedWith([marker, turnStopped, asyncQuestion], run)).toBe("Stopped");
  });

  it("says Waiting on you, not Stopped, when a question is pending before the journal records it", () => {
    // The question's journal status lands after the turn has already ended idle.
    expect(pausedWith([marker, turnStopped, question])).toBe("Waiting on you");
  });

  const turnEnded = { type: "response_end", ctx, status: "completed" } as unknown as AnyBlock;
  const unanswered = {
    ...(question as object),
    status: "responded",
    response: { action: "auto_resolved", reason: "unanswered" },
  } as unknown as AnyBlock;
  const queued = { tempId: "pend-1", pendingId: "pending-1", content: [], posted: true };
  // A message this page sent, promoted when the agent took it.
  const sent = { ...(said as object), stableKey: "pend-1" } as unknown as AnyBlock;
  const userSaid = (text: string, fields: Record<string, unknown> = {}) =>
    ({
      type: "user_message",
      ctx,
      content: [{ type: "input_text", text }],
      ...fields,
    }) as unknown as AnyBlock;

  it("never reads Stopped while a message sent instead of an answer waits for its turn", () => {
    vi.mocked(useSessionJournal).mockReturnValue({
      entries,
      isLoading: false,
      error: null,
      hasOlder: false,
      loadingOlder: false,
      loadOlder: vi.fn(),
      retry: vi.fn(),
    });
    const state = conversationRegistry.acquire("conv");
    state.setState({
      sessionStatus: "idle",
      backgroundTaskCount: 0,
      todos: [],
      blocks: [marker, turnEnded, question],
    });
    const { result } = renderHook(() => useSessionTasks("conv", true));
    const seen: (string | null)[] = [result.current.paused];
    // The person replies in the composer; the server holds the message.
    act(() => state.setState({ pendingUserMessages: [queued] }));
    seen.push(result.current.paused);
    // The new message resolves the question before its turn runs, and the idle
    // edge in between marks the queued message as having outlived a turn.
    act(() =>
      state.setState({
        blocks: [marker, turnEnded, unanswered],
        pendingUserMessages: [{ ...queued, outlivedTurn: true }],
      }),
    );
    seen.push(result.current.paused);
    // The agent takes the message: it commits before the turn's first block.
    act(() =>
      state.setState({ pendingUserMessages: [], blocks: [marker, turnEnded, unanswered, sent] }),
    );
    seen.push(result.current.paused);
    act(() => state.setState({ sessionStatus: "running" }));
    seen.push(result.current.paused);
    expect(seen).toEqual(["Waiting on you", null, null, null, null]);
  });

  it("keeps a Stop with a message still queued at Stopped", () => {
    const blocks = [marker, turnStopped, unanswered];
    expect(pausedWith(blocks, { pendingUserMessages: [queued], stopRequested: true })).toBe(
      "Stopped",
    );
    const run = { pendingUserMessages: [queued], activeResponse: { state: "cancelled" } };
    expect(pausedWith(blocks, run)).toBe("Stopped");
  });

  it("keeps a turn stopped after the person's message at Stopped", () => {
    const run = { activeResponse: { state: "cancelled" } };
    expect(pausedWith([marker, turnEnded, unanswered, sent], run)).toBe("Stopped");
  });

  it("reads a reloaded transcript ending on the person's message as Stopped", () => {
    // History carries no turn edges, so the stop after the message isn't visible.
    expect(pausedWith([marker, unanswered, said], { activeResponse: null })).toBe("Stopped");
  });

  it("does not take a runner's interrupt marker or host note for a new message", () => {
    const interrupt = userSaid("[Request interrupted by user]", { stableKey: "k1" });
    const hostNote = userSaid("[Host note: cut by a restart. A host update ran.]", {
      stableKey: "k2",
    });
    expect(pausedWith([marker, interrupt])).toBe("Stopped");
    expect(pausedWith([marker, hostNote])).toBe("Stopped");
  });

  it("keeps a queued message that outlived a turn edge off Stopped until the agent takes it", () => {
    // That edge is what ends the replaced turn, so dropping these reopens the flash.
    const run = { pendingUserMessages: [{ ...queued, outlivedTurn: true }] };
    expect(pausedWith([marker, turnEnded, unanswered], run)).toBeNull();
  });

  it("reads a failed new turn or a failed send as Stopped, not waiting", () => {
    const blocks = [marker, turnEnded, unanswered];
    expect(pausedWith([...blocks, sent], { sessionStatus: "failed" })).toBe("Stopped");
    const failedEnd = { type: "response_end", ctx, status: "failed" } as unknown as AnyBlock;
    expect(pausedWith([...blocks, sent, failedEnd])).toBe("Stopped");
    const run = { pendingUserMessages: [queued], failedInputs: [{ pendingId: "pending-1" }] };
    expect(pausedWith(blocks, run)).toBe("Stopped");
  });

  it("shows the next step, not Waiting on you, after a skipped question and the agent's reply", () => {
    // The plan is idle after step a; b is the next step.
    const planEntries = [plan, status(1, "a", "done")];
    const asked = {
      type: "elicitation",
      ctx,
      elicitationId: "question-2",
      status: "pending",
      message: "Which one?",
      targetSessionId: null,
    } as unknown as AnyBlock;
    // The person sent another message instead: the server resolved the question.
    const skipped = {
      ...(asked as object),
      status: "responded",
      response: { action: "auto_resolved", reason: "unanswered" },
    } as unknown as AnyBlock;
    const newMessage = userSaid("Skip that, carry on.", { stableKey: "skip-1" });
    const reply = {
      type: "text_done",
      ctx: { ...ctx, itemId: "msg-2" },
      fullText: "Skipping the question.",
      phase: "final_answer",
    } as unknown as AnyBlock;
    const turnDone = { type: "response_end", ctx, status: "completed" } as unknown as AnyBlock;
    vi.mocked(useSessionJournal).mockReturnValue({
      entries: planEntries,
      isLoading: false,
      error: null,
      hasOlder: false,
      loadingOlder: false,
      loadOlder: vi.fn(),
      retry: vi.fn(),
    });
    const state = conversationRegistry.acquire("conv");
    state.setState({
      sessionStatus: "idle",
      backgroundTaskCount: 0,
      todos: [],
      blocks: [marker, asked],
    });
    const { result } = renderHook(() => useSessionTasks("conv", true));
    expect(result.current.paused).toBe("Waiting on you");

    act(() => state.setState({ sessionStatus: "running", blocks: [marker, skipped, newMessage] }));
    act(() =>
      state.setState({
        sessionStatus: "idle",
        blocks: [marker, skipped, newMessage, reply, turnDone],
      }),
    );
    expect(result.current.paused).toBeNull();
    expect(taskPreviewText(result.current.progress, result.current.paused)).toBe("Next: b");
  });
});
