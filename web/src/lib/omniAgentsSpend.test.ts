import { describe, expect, it } from "vitest";
import { formatUsd, parseUsdInput, spendSummary } from "./omniAgentsApi";

describe("agent spend formatting", () => {
  it("shows whole dollars from $100, cents below, and a floor for tiny costs", () => {
    expect(formatUsd(312_400_000)).toBe("$312");
    expect(formatUsd(4_500_000)).toBe("$4.50");
    expect(formatUsd(3_000_000)).toBe("$3");
    expect(formatUsd(0)).toBe("$0");
    expect(formatUsd(2_000)).toBe("<$0.01");
    expect(formatUsd(99_999_999)).toBe("$100");
    expect(formatUsd(100_500_000)).toBe("$101");
    expect(formatUsd(4_505_000)).toBe("$4.51");
  });

  it("reads spend with and without a limit", () => {
    expect(spendSummary({ spent_micros: 312_000_000, limit_micros: 500_000_000 })).toBe(
      "$312 of $500 this month",
    );
    expect(spendSummary({ spent_micros: 312_000_000, limit_micros: null })).toBe("$312 this month");
  });

  it("parses typed dollars to micro-dollars and refuses anything else", () => {
    expect(parseUsdInput("500")).toBe(500_000_000);
    expect(parseUsdInput(" $1,250.75 ")).toBe(1_250_750_000);
    expect(parseUsdInput("0.10")).toBe(100_000);
    for (const bad of ["", "0", "-5", "abc", "1.234", "1e3"]) {
      expect(parseUsdInput(bad)).toBeNull();
    }
  });
});
