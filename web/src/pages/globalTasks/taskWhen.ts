/**
 * When a task last moved, as Gmail shows a message's time, in the viewer's time zone: the time
 * of day for today ("3:54 PM"), else the date ("Dec 28"), with the year when it isn't this
 * year. Never an age such as "49m".
 */
export function formatWhen(
  epochSeconds: number | null | undefined,
  now: Date = new Date(),
): string {
  if (!epochSeconds) return "";
  const when = new Date(epochSeconds * 1000);
  if (Number.isNaN(when.getTime())) return "";
  if (when.toDateString() === now.toDateString()) {
    return when.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  }
  return when.toLocaleDateString(
    undefined,
    when.getFullYear() === now.getFullYear()
      ? { month: "short", day: "numeric" }
      : { month: "short", day: "numeric", year: "numeric" },
  );
}

/** The full date and time, for the date cell's hover. */
export function formatWhenFull(epochSeconds: number | null | undefined): string {
  if (!epochSeconds) return "";
  const when = new Date(epochSeconds * 1000);
  if (Number.isNaN(when.getTime())) return "";
  return when.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}
