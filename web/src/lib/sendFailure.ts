import { ApiError, WRONG_REPLICA_CODE } from "./apiError";
import { formatDuration } from "./relativeTime";
import { ServerUnreachableError } from "./sessionsApi";

// Mirrors the server's ErrorCode.RUNNER_UNAVAILABLE (omnigent/errors.py) —
// the 503 returned by POST /events when a host-bound runner never connects
// within the connect-grace + relaunch window.
const RUNNER_UNAVAILABLE_CODE = "runner_unavailable";

// Replace only the server's no-context fallback; preserve phase-specific detail.
const RUNNER_UNAVAILABLE_TERSE_MESSAGE = "No runner bound for session";

/**
 * The request never reached the server, or a gateway in front of it found no server: a
 * restarting server. A coded or application-level answer is the server speaking, not an outage.
 */
export function isServerOutage(err: unknown): boolean {
  if (err instanceof ApiError) {
    return err.code === null && (err.status === 502 || err.status === 504);
  }
  return err instanceof ServerUnreachableError;
}

/**
 * The server refused a send before it reached a runner, because the session's runner is
 * reattaching to another replica (after a restart, say). Nothing was recorded, and the
 * refusal says to retry, so a held send resends it under the same stable id.
 */
export function isRunnerReattaching(err: unknown): boolean {
  return err instanceof ApiError && err.code === WRONG_REPLICA_CODE;
}

/**
 * Turn a thrown send failure into user-facing banner text + a code.
 *
 * Keep the runner-unavailable code and any phase-specific detail. Replace
 * only the server's no-context message with friendly copy.
 *
 * A 429 is a rate limiter turning the message away before the session saw it,
 * so it is `throttled` rather than a failure: the text says it wasn't sent and
 * names the `Retry-After` wait, promising none when the limiter sent none. It is
 * short enough for a card headline in a narrow chat column.
 */
export function describeSendFailure(err: unknown): {
  message: string;
  code: string;
  throttled?: true;
} {
  if (err instanceof ApiError && err.status === 429) {
    const retryAfterMs = err.retryAfterMs ?? 0;
    const next =
      retryAfterMs > 0 ? `in ${formatDuration(Math.ceil(retryAfterMs / 1_000))}` : "shortly";
    return {
      message: `Rate limited: not sent. Try again ${next}.`,
      code: err.code ?? "",
      throttled: true,
    };
  }
  if (isServerOutage(err)) {
    return {
      message: "Couldn't reach the server, so this wasn't sent. Try again.",
      code: "",
    };
  }
  if (err instanceof ApiError && err.code === RUNNER_UNAVAILABLE_CODE) {
    const informative = err.message && err.message !== RUNNER_UNAVAILABLE_TERSE_MESSAGE;
    return {
      message: informative
        ? err.message
        : "The runner didn't come online in time. Please try again.",
      code: RUNNER_UNAVAILABLE_CODE,
    };
  }
  if (err instanceof ApiError && err.code === WRONG_REPLICA_CODE) {
    // Routing detail (replicas, header names) means nothing to the person.
    return {
      message: "Couldn't reach the agent's machine just now, so this wasn't sent. Try again.",
      code: WRONG_REPLICA_CODE,
    };
  }
  if (err instanceof ApiError) {
    return { message: err.message, code: err.code ?? "" };
  }
  return { message: err instanceof Error ? err.message : String(err), code: "" };
}
