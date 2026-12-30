import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Bubble } from "@/lib/renderItems";
import type * as Capabilities from "@/lib/capabilities";
import type * as SessionsApi from "@/lib/sessionsApi";
import { continueFailedTurn } from "@/lib/sessionsApi";
import { LATE_REPLY_GRACE_MS } from "./TurnQuietNotice";
import {
  UnansweredTurnNotice,
  isCommittedUserTurn,
  showsUnansweredTurnNotice,
  type UnansweredTurnState,
} from "./UnansweredTurnNotice";

vi.mock("@/lib/capabilities", async (importOriginal) => ({
  ...(await importOriginal<typeof Capabilities>()),
  fetchServerStartedAt: vi.fn(() => Promise.resolve(null)),
}));

vi.mock("@/lib/sessionsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof SessionsApi>()),
  continueFailedTurn: vi.fn(() => Promise.resolve()),
}));

type UserBubble = Extract<Bubble, { kind: "user" }>;

const userBubble = (overrides: Partial<UserBubble> = {}): Bubble => ({
  kind: "user",
  itemId: "msg_1",
  content: [{ type: "input_text", text: "Add the cache." }],
  createdAtS: 1_700_000_000,
  ...overrides,
});

const assistantBubble: Bubble = {
  kind: "assistant",
  responseId: "resp_1",
  stableId: "resp_1",
  lifecycle: "completed",
  error: null,
  items: [{ kind: "text", itemId: "m1", text: "Done.", final: true }],
};

const settled: UnansweredTurnState = {
  sessionStatus: "idle",
  lastBubble: userBubble(),
  showsWorking: false,
  hasPendingElicitation: false,
  hasPendingInput: false,
  loading: false,
  graceOver: true,
};

describe("showsUnansweredTurnNotice", () => {
  it("shows for a settled session whose last bubble is the person's committed message", () => {
    expect(showsUnansweredTurnNotice(settled)).toBe(true);
  });

  it("never shows while the session is running, launching, waiting or failed", () => {
    for (const sessionStatus of ["running", "launching", "waiting", "failed"] as const) {
      expect(showsUnansweredTurnNotice({ ...settled, sessionStatus })).toBe(false);
    }
  });

  it("never shows when the last bubble is a reply, or there is none", () => {
    expect(showsUnansweredTurnNotice({ ...settled, lastBubble: assistantBubble })).toBe(false);
    expect(showsUnansweredTurnNotice({ ...settled, lastBubble: null })).toBe(false);
  });

  it("never shows over a working indicator, a pending question, or a loading transcript", () => {
    expect(showsUnansweredTurnNotice({ ...settled, showsWorking: true })).toBe(false);
    expect(showsUnansweredTurnNotice({ ...settled, hasPendingElicitation: true })).toBe(false);
    expect(showsUnansweredTurnNotice({ ...settled, loading: true })).toBe(false);
  });

  it("never shows while an input is pending, queued or failed", () => {
    expect(showsUnansweredTurnNotice({ ...settled, hasPendingInput: true })).toBe(false);
  });

  it("waits out the grace period", () => {
    expect(showsUnansweredTurnNotice({ ...settled, graceOver: false })).toBe(false);
  });

  it("counts only committed user bubbles", () => {
    expect(isCommittedUserTurn(userBubble())).toBe(true);
    expect(isCommittedUserTurn(userBubble({ pending: true }))).toBe(false);
    expect(isCommittedUserTurn(userBubble({ awaitingAgent: true }))).toBe(false);
    expect(isCommittedUserTurn(userBubble({ undelivered: true }))).toBe(false);
    expect(isCommittedUserTurn(userBubble({ shellCommand: "ls" }))).toBe(false);
    expect(
      isCommittedUserTurn(
        userBubble({
          rateLimited: {
            resendAt: null,
            refused: true,
            waitsForRetry: true,
            failed: false,
            retry: () => {},
            remove: () => {},
          },
        }),
      ),
    ).toBe(false);
    expect(isCommittedUserTurn(assistantBubble)).toBe(false);
    expect(isCommittedUserTurn(null)).toBe(false);
  });
});

describe("UnansweredTurnNotice", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(continueFailedTurn).mockClear();
  });
  afterEach(() => vi.useRealTimers());

  const renderNotice = (props: Partial<React.ComponentProps<typeof UnansweredTurnNotice>> = {}) =>
    render(
      <UnansweredTurnNotice
        conversationId="conv_1"
        readOnly={false}
        sessionStatus="idle"
        lastBubble={userBubble()}
        showsWorking={false}
        hasPendingElicitation={false}
        hasPendingInput={false}
        loading={false}
        {...props}
      />,
    );

  it("shows at once in a chat loaded already idle, with Continue sending a follow-up", async () => {
    renderNotice();
    expect(screen.getByTestId("turn-stopped-notice")).toBeTruthy();
    await act(async () => {
      fireEvent.click(screen.getByTestId("turn-stopped-continue"));
    });
    expect(continueFailedTurn).toHaveBeenCalledWith("conv_1");
  });

  it("omits Continue in a read-only chat", () => {
    renderNotice({ readOnly: true });
    expect(screen.getByTestId("turn-stopped-notice")).toBeTruthy();
    expect(screen.queryByTestId("turn-stopped-continue")).toBeNull();
  });

  it("renders nothing while the session runs, and then waits out the grace after it settles", () => {
    const { container, rerender } = renderNotice({ sessionStatus: "running" });
    expect(container.innerHTML).toBe("");
    rerender(
      <UnansweredTurnNotice
        conversationId="conv_1"
        readOnly={false}
        sessionStatus="idle"
        lastBubble={userBubble()}
        showsWorking={false}
        hasPendingElicitation={false}
        hasPendingInput={false}
        loading={false}
      />,
    );
    // The turn just ended in this tab: its reply may still be on its way.
    expect(screen.queryByTestId("turn-stopped-notice")).toBeNull();
    act(() => vi.advanceTimersByTime(LATE_REPLY_GRACE_MS - 1_000));
    expect(screen.queryByTestId("turn-stopped-notice")).toBeNull();
    act(() => vi.advanceTimersByTime(1_000));
    expect(screen.getByTestId("turn-stopped-notice")).toBeTruthy();
  });

  it("hides again when the reply lands during the grace", () => {
    const { rerender } = renderNotice({ sessionStatus: "running" });
    rerender(
      <UnansweredTurnNotice
        conversationId="conv_1"
        readOnly={false}
        sessionStatus="idle"
        lastBubble={userBubble()}
        showsWorking={false}
        hasPendingElicitation={false}
        hasPendingInput={false}
        loading={false}
      />,
    );
    act(() => vi.advanceTimersByTime(3_000));
    rerender(
      <UnansweredTurnNotice
        conversationId="conv_1"
        readOnly={false}
        sessionStatus="idle"
        lastBubble={assistantBubble}
        showsWorking={false}
        hasPendingElicitation={false}
        hasPendingInput={false}
        loading={false}
      />,
    );
    act(() => vi.advanceTimersByTime(LATE_REPLY_GRACE_MS));
    expect(screen.queryByTestId("turn-stopped-notice")).toBeNull();
  });

  it("holds back a message sent while idle until its turn ends and the grace runs out", () => {
    const sent = userBubble({ itemId: "msg_2" });
    const { rerender } = renderNotice({ lastBubble: null });
    rerender(
      <UnansweredTurnNotice
        conversationId="conv_1"
        readOnly={false}
        sessionStatus="idle"
        lastBubble={sent}
        showsWorking={false}
        hasPendingElicitation={false}
        hasPendingInput={false}
        loading={false}
      />,
    );
    // The runner hasn't reported running yet; the reply is still to come.
    act(() => vi.advanceTimersByTime(LATE_REPLY_GRACE_MS * 3));
    expect(screen.queryByTestId("turn-stopped-notice")).toBeNull();
    rerender(
      <UnansweredTurnNotice
        conversationId="conv_1"
        readOnly={false}
        sessionStatus="running"
        lastBubble={sent}
        showsWorking={false}
        hasPendingElicitation={false}
        hasPendingInput={false}
        loading={false}
      />,
    );
    rerender(
      <UnansweredTurnNotice
        conversationId="conv_1"
        readOnly={false}
        sessionStatus="idle"
        lastBubble={sent}
        showsWorking={false}
        hasPendingElicitation={false}
        hasPendingInput={false}
        loading={false}
      />,
    );
    expect(screen.queryByTestId("turn-stopped-notice")).toBeNull();
    act(() => vi.advanceTimersByTime(LATE_REPLY_GRACE_MS));
    expect(screen.getByTestId("turn-stopped-notice")).toBeTruthy();
  });

  it("shows at once when the transcript finishes loading on an unanswered message", () => {
    const { rerender } = renderNotice({ lastBubble: null, loading: true });
    rerender(
      <UnansweredTurnNotice
        conversationId="conv_1"
        readOnly={false}
        sessionStatus="idle"
        lastBubble={userBubble()}
        showsWorking={false}
        hasPendingElicitation={false}
        hasPendingInput={false}
        loading={true}
      />,
    );
    rerender(
      <UnansweredTurnNotice
        conversationId="conv_1"
        readOnly={false}
        sessionStatus="idle"
        lastBubble={userBubble()}
        showsWorking={false}
        hasPendingElicitation={false}
        hasPendingInput={false}
        loading={false}
      />,
    );
    expect(screen.getByTestId("turn-stopped-notice")).toBeTruthy();
  });

  it("renders nothing for a pending message", () => {
    const { container } = renderNotice({
      lastBubble: userBubble({ pending: true, itemId: "tmp_1" }),
    });
    expect(container.innerHTML).toBe("");
  });
});
