// How a failed send reads, including a 429's calm "not sent" text with or without a wait.
import { describe, expect, it } from "vitest";
import { describeSendFailure, isRunnerReattaching, isServerOutage } from "./sendFailure";
import { ApiError, ServerUnreachableError } from "./sessionsApi";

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

  it("never shows routing detail when a send reached the wrong replica", () => {
    const error = new ApiError(
      "session runner is on another replica; resend with header X-Databricks-Omnigent-Slice-Key: h1",
      400,
      "wrong_replica",
    );
    const { message, code } = describeSendFailure(error);
    expect(code).toBe("wrong_replica");
    expect(message).not.toMatch(/replica|header|slice/i);
  });
});

describe("isServerOutage", () => {
  it("counts a dropped connection and a gateway with no server behind it, not other errors", () => {
    expect(isServerOutage(new ServerUnreachableError())).toBe(true);
    expect(isServerOutage(new ApiError("502 Bad Gateway", 502, null))).toBe(true);
    expect(isServerOutage(new ApiError("504 Gateway Timeout", 504, null))).toBe(true);
    expect(isServerOutage(new ApiError("temporarily unavailable", 503, null))).toBe(false);
    expect(isServerOutage(new ApiError("runner_unavailable", 503, "runner_unavailable"))).toBe(
      false,
    );
    expect(isServerOutage(new TypeError("Cannot read properties of undefined"))).toBe(false);
  });
});

describe("isRunnerReattaching", () => {
  it("counts only a wrong_replica refusal, the server asking for a retry", () => {
    expect(isRunnerReattaching(new ApiError("retry", 400, "wrong_replica"))).toBe(true);
    expect(isRunnerReattaching(new ApiError("host is offline", 409, "host_offline"))).toBe(false);
    expect(isRunnerReattaching(new ServerUnreachableError())).toBe(false);
    expect(isRunnerReattaching(new ApiError("Session not found", 404, "not_found"))).toBe(false);
  });
});
