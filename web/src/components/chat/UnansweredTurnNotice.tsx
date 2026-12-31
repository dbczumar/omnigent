// A turn that ended with no output from the agent, not even a failure, leaves the
// person's message as the last thing on the page. This shows the stop notice there,
// since the assistant-bubble notices never render without a bubble.
import { useState } from "react";
import { useOmniAgentName } from "@/hooks/useIsOmniAgentThread";
import type { Bubble } from "@/lib/renderItems";
import { continueFailedTurn } from "@/lib/sessionsApi";
import type { SessionStatus } from "@/lib/types";
import { useLateReplyGraceOver } from "./TurnQuietNotice";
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
    !bubble.cancelled &&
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
  const graceOver = useLateReplyGraceOver(seen.endedAt);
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
