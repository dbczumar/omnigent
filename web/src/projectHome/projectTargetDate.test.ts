import { describe, expect, it } from "vitest";
import { parseTargetDate, targetDateChipLabel } from "./projectTargetDate";

const now = new Date(2026, 11, 27, 15, 30);

describe("parseTargetDate", () => {
  it("reads a stored calendar day as that local day", () => {
    const date = parseTargetDate("2027-01-01");
    expect(date).not.toBeNull();
    expect([date?.getFullYear(), date?.getMonth(), date?.getDate()]).toEqual([2027, 0, 1]);
  });

  it.each([undefined, null, 20270101, "", "2027-1-1", "2027-02-30", "tomorrow"])(
    "ignores %p, which is no calendar day",
    (value) => {
      expect(parseTargetDate(value)).toBeNull();
    },
  );
});

describe("targetDateChipLabel", () => {
  it("shows the day and the time left", () => {
    expect(targetDateChipLabel(new Date(2027, 0, 1), now)).toBe("Jan 1 · in 5 days");
  });

  it("names today, tomorrow and yesterday", () => {
    expect(targetDateChipLabel(new Date(2026, 11, 27), now)).toBe("Dec 27 · today");
    expect(targetDateChipLabel(new Date(2026, 11, 28), now)).toBe("Dec 28 · tomorrow");
    expect(targetDateChipLabel(new Date(2026, 11, 26), now)).toBe("Dec 26 · yesterday");
  });

  it("says how long ago a passed date was", () => {
    expect(targetDateChipLabel(new Date(2026, 11, 20), now)).toBe("Dec 20 · 7 days ago");
  });

  it("adds the year only to a date far enough off to be ambiguous", () => {
    expect(targetDateChipLabel(new Date(2028, 0, 1), now)).toBe("Jan 1, 2028 · in 370 days");
  });
});
