import { describe, expect, it } from "vitest";

import { formatWhen, formatWhenFull } from "@/pages/globalTasks/taskWhen";

const at = (y: number, m: number, d: number, h = 0, min = 0) =>
  new Date(y, m - 1, d, h, min).getTime() / 1000;

describe("formatWhen", () => {
  const now = new Date(2026, 11, 29, 17, 0);

  it("shows today's time of day, never an age", () => {
    const text = formatWhen(at(2026, 12, 29, 15, 54), now);
    expect(text).toBe(
      new Date(2026, 11, 29, 15, 54).toLocaleTimeString(undefined, {
        hour: "numeric",
        minute: "2-digit",
      }),
    );
    expect(text).not.toMatch(/\d+[mh]$/);
  });

  it("shows an earlier day this year as month and day", () => {
    expect(formatWhen(at(2026, 12, 28, 23, 59), now)).toBe(
      new Date(2026, 11, 28).toLocaleDateString(undefined, { month: "short", day: "numeric" }),
    );
  });

  it("adds the year for another year", () => {
    const text = formatWhen(at(2025, 12, 28), now);
    expect(text).toContain("2025");
  });

  it("leaves a missing time empty", () => {
    expect(formatWhen(null, now)).toBe("");
    expect(formatWhen(0, now)).toBe("");
    expect(formatWhenFull(undefined)).toBe("");
  });
});
