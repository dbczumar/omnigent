/** A target date label's day like "Jan 8", or the raw value when it isn't an ISO day. */
export function formatTargetDate(value: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return value;
  // A local date: parsing the string as UTC would show the day before west of Greenwich.
  const day = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  // Date rolls an impossible day ("2027-02-30") into the next month; show those as written.
  if (day.getMonth() !== Number(match[2]) - 1 || day.getDate() !== Number(match[3])) return value;
  return day.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}
