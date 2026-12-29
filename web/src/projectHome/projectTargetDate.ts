// A project's optional target date, stored in its config as a calendar day.

const TARGET_DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;
const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * The local calendar day a stored `target_date` names, or `null` for anything that isn't a
 * real `YYYY-MM-DD` day; the server stores config untyped.
 *
 * @param value - The stored value, e.g. `"2027-01-01"`.
 */
export function parseTargetDate(value: unknown): Date | null {
  if (typeof value !== "string") return null;
  const match = TARGET_DATE_PATTERN.exec(value);
  if (!match) return null;
  const [year, month, day] = [Number(match[1]), Number(match[2]) - 1, Number(match[3])];
  const date = new Date(year, month, day);
  if (date.getFullYear() !== year || date.getMonth() !== month || date.getDate() !== day) {
    return null;
  }
  return date;
}

/** Whole calendar days from *now*'s day to *target*; negative once it has passed. */
function daysUntil(target: Date, now: Date): number {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  // Rounding absorbs a daylight-saving day that is an hour short or long.
  return Math.round((target.getTime() - today.getTime()) / DAY_MS);
}

function timeLeft(days: number): string {
  if (days === 0) return "today";
  if (days === 1) return "tomorrow";
  if (days === -1) return "yesterday";
  return days > 0 ? `in ${days} days` : `${-days} days ago`;
}

/** Beyond this many days either way, a month and day alone could name another year. */
const YEAR_SHOWN_AFTER_DAYS = 300;

/**
 * The header chip's text for a target date, e.g. `"Jan 1 · in 5 days"`. The year shows only
 * for a date far enough off that the month and day alone would be ambiguous.
 */
export function targetDateChipLabel(target: Date, now: Date = new Date()): string {
  const days = daysUntil(target, now);
  const day = target.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    ...(Math.abs(days) > YEAR_SHOWN_AFTER_DAYS ? { year: "numeric" } : {}),
  });
  return `${day} · ${timeLeft(days)}`;
}
