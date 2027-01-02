// How a failed send reads, including a 429's calm "not sent" text with or without a wait.
import { describe, expect, it } from "vitest";
import {
  describeSendFailure,
  sanitizeSendFailureMessage,
  WRONG_REPLICA_USER_MESSAGE,
} from "./sendFailure";
import { ApiError } from "./sessionsApi";

describe("describeSendFailure", () => {
  it.each([
    [10_000, "Try again in 10s."],
    [1_500, "Try again in 2s."],
    [60_000, "Try again in 1m."],
    [125_000, "Try again in 2m 5s."],
  ])("names a %i ms Retry-After wait on a throttled send", (retryAfterMs, next) => {
    const error = new ApiError("Too many requests", 429, "rate_limited", retryAfterMs);
    expect(describeSendFailure(error)).toEqual({
      message: `Rate limited: not sent. ${next}`,
      code: "rate_limited",
      throttled: true,
    });
  });

  it.each([null, 0])("promises no wait when a 429's Retry-After is %s", (retryAfterMs) => {
    const error = new ApiError(
      "Too many requests. Please wait a moment and try again.",
      429,
      null,
      retryAfterMs,
    );
    expect(describeSendFailure(error)).toEqual({
      message: "Rate limited: not sent. Try again shortly.",
      code: "",
      throttled: true,
    });
  });

  it("leaves other failures unthrottled", () => {
    const error = new ApiError("Session not found", 404, "not_found");
    expect(describeSendFailure(error)).toEqual({ message: "Session not found", code: "not_found" });
  });

  it("scrubs internal replica and header instructions from wrong_replica errors", () => {
    const error = new ApiError(
      "host is on another replica; resend with header X-Databricks-Omnigent-Slice-Key: host_123",
      400,
      "wrong_replica",
    );
    expect(describeSendFailure(error)).toEqual({
      message: WRONG_REPLICA_USER_MESSAGE,
      code: "wrong_replica",
    });
    expect(sanitizeSendFailureMessage("host is on another replica", "wrong_replica")).toBe(
      WRONG_REPLICA_USER_MESSAGE,
    );
  });

  it("keys the scrub on the error code, not the message text", () => {
    expect(sanitizeSendFailureMessage("the build moved to another replica", "conflict")).toBe(
      "the build moved to another replica",
    );
  });
});
