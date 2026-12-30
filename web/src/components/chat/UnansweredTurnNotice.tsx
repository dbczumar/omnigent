// A turn that ended with no output from the agent, not even a failure, leaves the
// person's message as the last thing on the page. This shows the stop notice there,
// since the assistant-bubble notices never render without a bubble.
import { useEffect, useState } from "react";
import { useOmniAgentName } from "@/hooks/useIsOmniAgentThread";
import type { Bubble } from "@/lib/renderItems";
import { continueFailedTurn } from "@/lib/sessionsApi";
import type { SessionStatus } from "@/lib/types";
import { LATE_REPLY_GRACE_MS } from "./TurnQuietNotice";
import { TurnStoppedNotice } from "./TurnStoppedNotice";

type UserBubble = Extract<Bubble, { kind: "user" }>;

/** A user bubble the server has accepted into the transcript, not one still on its way. */
export function isCommittedUserTurn(bubble: Bubble | null): bubble is UserBubble {
  return (
    bubble?.kind === "user" &&
    !bubble.pending &&
    !bubble.awaitingAgent &&
    !bubble.stillSending &&
    !bubble.accepted &&
    !bubble.waiting &&
    !bubble.undelivered &&
    !bubble.rateLimited &&
    !bubble.uploadFailure &&
    // A `!command` runs in the terminal and never gets a reply.
    bubble.shellCommand === undefined
  );
}

export interface UnansweredTurnState {
  sessionStatus: SessionStatus;
  /** The last bubble on the page, or null when the transcript is empty. */
  lastBubble: Bubble | null;
  showsWorking: boolean;
  hasPendingElicitation: boolean;
  /** Messages still sending, queued, or failed for this conversation. */
  hasPendingInput: boolean;
  loading: boolean;
  /** False while this tab is still inside the late-reply grace of a turn's end. */
  graceOver: boolean;
}

export function showsUnansweredTurnNotice(state: UnansweredTurnState): boolean {
  return (
    state.sessionStatus === "idle" &&
    !state.showsWorking &&
    !state.hasPendingElicitation &&
    !state.hasPendingInput &&
    !state.loading &&
    state.graceOver &&
    isCommittedUserTurn(state.lastBubble)
  );
}

/** True once the grace after `endedAt` has run out; `endedAt` null means it never applies. */
function useGraceOver(endedAt: number | null): boolean {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (endedAt === null) return undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // A timer can fire a little before the wall clock reaches its mark, so check again then.
    const check = () => {
      const current = Date.now();
      setNow(current);
      const remaining = endedAt + LATE_REPLY_GRACE_MS - current;
      if (remaining > 0) timer = setTimeout(check, remaining);
    };
    check();
    return () => clearTimeout(timer);
  }, [endedAt]);
  return endedAt === null || now - endedAt >= LATE_REPLY_GRACE_MS;
}

export function UnansweredTurnNotice({
  conversationId,
  readOnly,
  sessionStatus,
  lastBubble,
  showsWorking,
  hasPendingElicitation,
  hasPendingInput,
  loading,
}: {
  conversationId: string | null;
  readOnly: boolean;
  sessionStatus: SessionStatus;
  lastBubble: Bubble | null;
  showsWorking: boolean;
  hasPendingElicitation: boolean;
  hasPendingInput: boolean;
  loading: boolean;
}) {
  const agentName = useOmniAgentName(conversationId);
  const lastUserId = isCommittedUserTurn(lastBubble) ? lastBubble.itemId : null;
  // This tab's own record of the turn's end. A native harness reports the end before its
  // forwarder posts the reply, so the notice is held back for a grace after it. A message
  // that appears live waits for the turn's end, since a send doesn't flip the status to
  // running at once. A chat opened already idle, or still loading, is the baseline.
  // Set during render so the notice never shows for a frame before the grace starts.
  const [seen, setSeen] = useState(() => ({
    status: sessionStatus,
    userId: lastUserId,
    endedAt: null as number | null,
    awaitingEnd: false,
  }));
  if (seen.status !== sessionStatus || seen.userId !== lastUserId) {
    const ended = sessionStatus === "idle" && seen.status !== "idle";
    const appeared = !loading && lastUserId !== null && lastUserId !== seen.userId;
    setSeen({
      status: sessionStatus,
      userId: lastUserId,
      endedAt: ended ? Date.now() : seen.endedAt,
      awaitingEnd: ended ? false : appeared || seen.awaitingEnd,
    });
  }
  const graceOver = useGraceOver(seen.endedAt);
  const shown =
    conversationId !== null &&
    showsUnansweredTurnNotice({
      sessionStatus,
      lastBubble,
      showsWorking,
      hasPendingElicitation,
      hasPendingInput,
      loading,
      graceOver: graceOver && !seen.awaitingEnd,
    });
  if (!shown || !isCommittedUserTurn(lastBubble) || conversationId === null) return null;
  return (
    <TurnStoppedNotice
      agentName={agentName}
      lastActivityS={lastBubble.createdAtS ?? null}
      onContinue={readOnly ? undefined : () => continueFailedTurn(conversationId)}
    />
  );
}
