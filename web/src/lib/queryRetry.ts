import { ApiError, WRONG_REPLICA_CODE } from "@/lib/apiError";
import { rateLimitWaitMs } from "@/lib/throttleWindow";

// Pacing for automatic query retries. The delay doubles from 1 s up to 30 s and
// is jittered to 50–150% of that, so clients that failed together (a pod
// restart, a throttling burst) don't come back together. A server's
// Retry-After wins, stretched by up to a quarter for the same reason.

export const QUERY_RETRY_BASE_MS = 1_000;
export const QUERY_RETRY_MAX_MS = 30_000;
/** Longest Retry-After wait; a larger hint is capped here, before jitter. */
export const QUERY_RETRY_AFTER_MAX_MS = 60_000;
/** Extra wait added on top of a Retry-After, as a fraction of it. */
export const RETRY_AFTER_JITTER = 0.25;

// Client errors that a retry can fix: request timeout, too early, throttled.
const RETRYABLE_CLIENT_STATUSES = new Set([408, 425, 429]);
// Refusals the same request meets again: no session, no access, no such route.
const LASTING_REFUSAL_STATUSES = new Set([401, 403, 404]);

/**
 * Whether repeating a failed request can succeed.
 *
 * @param error - The query's error.
 * @returns `false` for a client error the same request will hit again (bad
 *   input, missing session, no access); `true` for 5xx, throttling,
 *   `wrong_replica`, network failures, and errors without a status.
 */
export function isRetryableRequestError(error: unknown): boolean {
  if (error instanceof ApiError) {
    // A 400 `wrong_replica` is routing, not the request: it clears once Dicer
    // finishes reassigning keys, e.g. while pods roll.
    if (error.code === WRONG_REPLICA_CODE) return true;
    return error.status >= 500 || RETRYABLE_CLIENT_STATUSES.has(error.status);
  }
  return true;
}

/**
 * A query `retry` that repeats only what a retry can fix, as many times as
 * TanStack's default: a refusal or bad request fails at once.
 */
export function retryTransientErrors(failureCount: number, error: unknown): boolean {
  return failureCount < 3 && isRetryableRequestError(error);
}

/**
 * Whether the server refused a request for good: no session, no access, or no
 * such route. A read that hits one stops polling and hides what it showed.
 *
 * @param error - The query's or request's error.
 * @returns `true` for an `ApiError` with status 401, 403 or 404.
 */
export function isLastingRefusal(error: unknown): error is ApiError & { status: 401 | 403 | 404 } {
  return error instanceof ApiError && LASTING_REFUSAL_STATUSES.has(error.status);
}

/**
 * Delay before retry number `failureCount + 1`; the default `retryDelay` for
 * every query.
 *
 * @param failureCount - Failures so far, starting at 0.
 * @param error - The failure, whose Retry-After takes precedence.
 * @returns The jittered delay in milliseconds, never shorter than the page's
 *   open rate-limit window.
 */
export function queryRetryDelay(failureCount: number, error: unknown): number {
  return Math.max(ownRetryDelay(failureCount, error), rateLimitWaitMs());
}

function ownRetryDelay(failureCount: number, error: unknown): number {
  if (error instanceof ApiError && error.retryAfterMs !== null) {
    // Every throttled client got the same hint; stretch it by up to a quarter
    // so they don't all return in the same second.
    const wait = Math.min(error.retryAfterMs, QUERY_RETRY_AFTER_MAX_MS);
    return wait + Math.random() * wait * RETRY_AFTER_JITTER;
  }
  const base = Math.min(QUERY_RETRY_BASE_MS * 2 ** failureCount, QUERY_RETRY_MAX_MS);
  return base / 2 + Math.random() * base;
}

/** Longest one attempt at a read the new-chat composer waits on may take. */
export const CONFIG_READ_TIMEOUT_MS = 20_000;

/**
 * A deadline for one attempt at a read: `signal` aborts it with a retryable 504
 * `ApiError` after *timeoutMs*, and follows *signal* when the caller has one.
 * A request that hangs (a pod rolled mid-request) would otherwise hold its
 * query pending for good, since retries only follow a failure. Call `clear`
 * once the read settles so its timer and listener don't outlive it.
 */
export function startReadDeadline(
  signal?: AbortSignal,
  timeoutMs = CONFIG_READ_TIMEOUT_MS,
): { signal: AbortSignal; clear: () => void } {
  // A timer rather than AbortSignal.timeout, so fake timers in tests drive it too.
  const controller = new AbortController();
  const timer = setTimeout(
    () => controller.abort(new ApiError(`Request timed out after ${timeoutMs / 1000}s`, 504, null)),
    timeoutMs,
  );
  // AbortSignal.any is missing on older Safari, so forward the caller's abort by hand.
  const forward = () => {
    clearTimeout(timer);
    controller.abort(signal?.reason);
  };
  if (signal?.aborted) forward();
  else signal?.addEventListener("abort", forward, { once: true });
  return {
    signal: controller.signal,
    clear: () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", forward);
    },
  };
}

/**
 * Runs *read* under a {@link startReadDeadline}, body included, and clears the
 * deadline once it settles.
 */
export async function withReadDeadline<T>(
  read: (signal: AbortSignal) => Promise<T>,
  { signal, timeoutMs }: { signal?: AbortSignal; timeoutMs?: number } = {},
): Promise<T> {
  const deadline = startReadDeadline(signal, timeoutMs);
  try {
    return await read(deadline.signal);
  } catch (error) {
    // A transport may reject a deadline abort with a plain AbortError, which reads
    // as lasting; the deadline's own reason keeps it retryable. Any other error,
    // such as a refusal read just as the deadline passed, stands.
    const aborted = error instanceof DOMException && error.name === "AbortError";
    throw deadline.signal.aborted && aborted ? deadline.signal.reason : error;
  } finally {
    deadline.clear();
  }
}

/**
 * Default query options shared by the standalone app and the embed. Chat-tuned:
 * 30 s fresh, no window-focus refetch (noisy for chat), paced retries.
 */
export const APP_QUERY_DEFAULTS = {
  staleTime: 30_000,
  refetchOnWindowFocus: false,
  retryDelay: queryRetryDelay,
} as const;
