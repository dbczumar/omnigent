import { type RefObject, useLayoutEffect, useRef, useState } from "react";

/** Which parts of a board's header give way so the rest fits beside its title. */
export interface HeaderFit {
  /** The member chips show as one team chip that lists them. */
  teamFolded: boolean;
  /** Spend shows only its total. */
  spendShort: boolean;
  /** Even folded and short, the parts don't fit: the title gives way first. */
  crowded: boolean;
}

/** Widths in px; a part the row doesn't show is `null`. */
export interface HeaderFitWidths {
  /**
   * The width the team and spend can take: the row's free space plus what they take now, less
   * what the row is squeezing out of the title and the meta. That sum is the same whichever
   * forms show.
   */
  room: number;
  team: { open: number; folded: number } | null;
  /** What the date and lead chips could still give by truncating their labels. */
  give?: number;
  spend: { full: number; short: number } | null;
}

const SHOW_ALL: HeaderFit = { teamFolded: false, spendShort: false, crowded: false };

// Marks the parts the fit measures. The `open`, `folded`, `full` and `short` widths come from
// inert copies, so they read the same whichever form is showing.
export const FIT_SLACK = "data-fit-slack";
/** A part that clips or truncates what it holds; what it hides counts against the room. */
export const FIT_SQUEEZE = "data-fit-squeeze";
/** A label that truncates, before the title gives way, once the team and spend are small. */
export const FIT_GIVE = "data-fit-give";
export const FIT_TEAM = "data-fit-team";
export const FIT_TEAM_OPEN = "data-fit-team-open";
export const FIT_TEAM_FOLDED = "data-fit-team-folded";
export const FIT_SPEND = "data-fit-spend";
export const FIT_SPEND_LABEL = "data-fit-spend-label";
export const FIT_SPEND_FULL = "data-fit-spend-full";
export const FIT_SPEND_SHORT = "data-fit-spend-short";

/**
 * The member chips stay whole or fold into one team chip; then spend falls back to its total.
 * Neither truncates mid-label. Then the date and lead chips truncate, and only when that's not
 * enough does the title give way. A form already showing keeps 2px of grace and a hidden one needs
 * 2px to spare, so rounded widths can't flip it back and forth.
 */
export function chooseHeaderFit(
  { room, team, spend, give = 0 }: HeaderFitWidths,
  current: HeaderFit = SHOW_ALL,
): HeaderFit {
  const fits = (need: number, showing: boolean) => need <= room + (showing ? 2 : -2);
  const spendFull = spend?.full ?? 0;
  if (fits((team?.open ?? 0) + spendFull, !current.teamFolded && !current.spendShort))
    return SHOW_ALL;
  const teamFolded = team !== null;
  const teamWidth = team?.folded ?? 0;
  if (fits(teamWidth + spendFull, !current.spendShort))
    return { teamFolded, spendShort: false, crowded: false };
  const spendShort = spend !== null;
  const crowded = !fits(teamWidth + (spend?.short ?? 0) - give, !current.crowded);
  return { teamFolded, spendShort, crowded };
}

const FIT_PARTS = [
  FIT_SLACK,
  FIT_SQUEEZE,
  FIT_TEAM,
  FIT_TEAM_OPEN,
  FIT_TEAM_FOLDED,
  FIT_SPEND,
  FIT_SPEND_FULL,
  FIT_SPEND_SHORT,
]
  .map((attribute) => `[${attribute}]`)
  .join(",");

function measureHeaderFit(row: HTMLElement): HeaderFitWidths {
  const width = (attribute: string) =>
    row.querySelector(`[${attribute}]`)?.getBoundingClientRect().width ?? null;
  const teamNow = width(FIT_TEAM);
  const teamOpen = width(FIT_TEAM_OPEN);
  const teamFolded = width(FIT_TEAM_FOLDED);
  const spendNow = width(FIT_SPEND);
  const spendLabel = width(FIT_SPEND_LABEL);
  const spendFull = width(FIT_SPEND_FULL);
  const spendShort = width(FIT_SPEND_SHORT);
  const team =
    teamNow !== null && teamOpen !== null && teamFolded !== null
      ? { now: teamNow, open: teamOpen, folded: teamFolded }
      : null;
  // The button's padding and icon around its label, the same in either form.
  const spendChrome = spendNow !== null && spendLabel !== null ? spendNow - spendLabel : null;
  const spend =
    spendNow !== null && spendChrome !== null && spendFull !== null && spendShort !== null
      ? { now: spendNow, full: spendFull + spendChrome, short: spendShort + spendChrome }
      : null;
  let squeezed = 0;
  const squeezing = [...row.querySelectorAll<HTMLElement>(`[${FIT_SQUEEZE}]`)];
  if (row.hasAttribute(FIT_SQUEEZE)) squeezing.push(row);
  for (const element of squeezing)
    squeezed += Math.max(0, element.scrollWidth - element.clientWidth);
  let give = 0;
  for (const label of row.querySelectorAll(`[${FIT_GIVE}]`)) give += label.scrollWidth;
  return {
    room: (width(FIT_SLACK) ?? 0) + (team?.now ?? 0) + (spend?.now ?? 0) - squeezed,
    team: team && { open: team.open, folded: team.folded },
    spend: spend && { full: spend.full, short: spend.short },
    give,
  };
}

/**
 * Chooses the header's forms from the row's widths, before paint and again whenever the row or a
 * measured part resizes. The row holds a `[data-fit-slack]` spacer that takes its free space.
 */
export function useHeaderFit(rowRef: RefObject<HTMLElement | null>): HeaderFit {
  const [fit, setFit] = useState(SHOW_ALL);
  const resizes = useRef<ResizeObserver | null>(null);
  const mutations = useRef<{ row: Element; observer: MutationObserver } | null>(null);
  const observed = useRef(new Set<Element>());
  const measure = useRef(() => {});
  // eslint-disable-next-line react-hooks/exhaustive-deps -- measures after every commit by design
  useLayoutEffect(() => {
    const row = rowRef.current;
    if (!row) return;
    // Watches every measured box, including ones the team and spend mount when their own data
    // loads, which don't commit this component.
    const watch = () => {
      if (typeof ResizeObserver === "undefined") return;
      const observer = (resizes.current ??= new ResizeObserver(() => measure.current()));
      for (const element of observed.current) {
        if (element.isConnected) continue;
        observer.unobserve(element);
        observed.current.delete(element);
      }
      const parts = row.querySelectorAll(FIT_PARTS);
      for (const element of [row, ...parts]) {
        if (observed.current.has(element)) continue;
        observed.current.add(element);
        observer.observe(element);
      }
    };
    measure.current = () => {
      watch();
      setFit((current) => {
        const next = chooseHeaderFit(measureHeaderFit(row), current);
        return next.teamFolded === current.teamFolded &&
          next.spendShort === current.spendShort &&
          next.crowded === current.crowded
          ? current
          : next;
      });
    };
    if (mutations.current?.row !== row && typeof MutationObserver !== "undefined") {
      mutations.current?.observer.disconnect();
      const observer = new MutationObserver(() => measure.current());
      observer.observe(row, { childList: true, subtree: true, characterData: true });
      mutations.current = { row, observer };
    }
    measure.current();
  });
  useLayoutEffect(
    () => () => {
      resizes.current?.disconnect();
      resizes.current = null;
      mutations.current?.observer.disconnect();
      mutations.current = null;
      observed.current.clear();
    },
    [],
  );
  return fit;
}
