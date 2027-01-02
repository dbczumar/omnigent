import { formatDuration } from "./relativeTime";
import { ApiError, WRONG_REPLICA_CODE } from "./apiError";

// Mirrors the server's ErrorCode.RUNNER_UNAVAILABLE (omnigent/errors.py) —
// the 503 returned by POST /events when a host-bound runner never connects
// within the connect-grace + relaunch window.
const RUNNER_UNAVAILABLE_CODE = "runner_unavailable";

// Replace only the server's no-context fallback; preserve phase-specific detail.
const RUNNER_UNAVAILABLE_TERSE_MESSAGE = "No runner bound for session";

/** Calm user-facing copy replacing internal replica/slice-key routing instructions. */
export const WRONG_REPLICA_USER_MESSAGE =
  "The connection to this session's host was momentarily routed elsewhere. Try sending your message again.";

/** Replace a `wrong_replica` refusal's internal routing instructions with user-facing copy. */
export function sanitizeSendFailureMessage(message: string, code: string): string {
  if (code === WRONG_REPLICA_CODE) {
    return WRONG_REPLICA_USER_MESSAGE;
  }
  return message;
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
    return { message: WRONG_REPLICA_USER_MESSAGE, code: WRONG_REPLICA_CODE };
  }
  if (err instanceof ApiError) {
    const code = err.code ?? "";
    return { message: sanitizeSendFailureMessage(err.message, code), code };
  }
  const raw = err instanceof Error ? err.message : String(err);
  return { message: sanitizeSendFailureMessage(raw, ""), code: "" };
}
