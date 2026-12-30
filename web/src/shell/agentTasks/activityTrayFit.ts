// How an agent chat's activity tray fits one row. The row never wraps: when its chips don't all
// fit, the watched sources merge into one "Watching N" chip first, then the running tasks that
// don't fit go into a "+N more" chip. On a phone an overflowing row is just "N running" and
// "Watching N".

import { type RefObject, useLayoutEffect, useRef, useState } from "react";
import type { GlobalTask } from "@/lib/globalTasksApi";

/**
 * Running tasks in the order they get the row's room: the newest-started first, by when each
 * last moved, which is when it went to work. A tie keeps the list's order.
 */
export function newestStartedFirst(rows: readonly GlobalTask[]): GlobalTask[] {
  const startedAt = (row: GlobalTask) => row.last_moved_at ?? row.created_at;
  return [...rows].sort((one, other) => startedAt(other) - startedAt(one));
}

export interface ActivityTrayFit {
  /** How many task chips show, from the front of the tray's order. */
  shownTasks: number;
  /** Every task is behind one "N running" chip. */
  tasksMerged: boolean;
  /** Every source is behind one "Watching N" chip. */
  sourcesMerged: boolean;
}

/** Natural widths, in CSS pixels. */
export interface ActivityTrayMeasurements {
  /** The row's content width. */
  available: number;
  /** The row's gap, paid between each pair of chips it shows. */
  gap: number;
  /** Each task chip, in the tray's order, with its title whole or at the chip's widest. */
  tasks: readonly number[];
  /** Each source chip, in the tray's order. */
  sources: readonly number[];
  /** The "Watching N" chip. */
  watching: number;
  /** The "+N more" chip, at its widest count and with the new-task dot. */
  more: number;
  /** The narrowest a task chip's title truncates to. */
  taskMin: number;
}

/** The browser lays out in 64ths of a pixel, so widths agree to within one. */
const LAYOUT_UNIT = 1 / 64;

/** The width chips take in one row, with the gap between each pair. */
export function activityTrayWidth(widths: readonly number[], gap: number): number {
  return widths.reduce((total, width) => total + width, 0) + gap * Math.max(0, widths.length - 1);
}

export function showEverything(taskCount: number): ActivityTrayFit {
  return { shownTasks: taskCount, tasksMerged: false, sourcesMerged: false };
}

/**
 * The roomiest arrangement that fits, in order: every chip; the sources merged, with as many
 * whole task chips as fit and "+N more" for the rest; one task chip truncated to its minimum
 * beside "+N more"; every task in one "N running" chip. A single task or source is never
 * merged: it truncates in place, as it does in a row with nothing else in it. `compact` (a
 * phone) goes straight from every chip to "N running" and "Watching N".
 */
export function fitActivityTray(
  measurements: ActivityTrayMeasurements,
  compact: boolean,
): ActivityTrayFit {
  const { available, gap, tasks, sources, watching, more, taskMin } = measurements;
  const taskCount = tasks.length;
  const fits = (widths: readonly number[]) =>
    activityTrayWidth(widths, gap) <= available + LAYOUT_UNIT;
  if (taskCount + sources.length <= 1 || fits([...tasks, ...sources])) {
    return showEverything(taskCount);
  }
  const sourcesMerged = sources.length > 1;
  const sourceWidths = sourcesMerged ? [watching] : sources;
  const allInOne = { shownTasks: 0, tasksMerged: taskCount > 1, sourcesMerged };
  if (compact) return taskCount > 1 ? allInOne : { ...allInOne, shownTasks: taskCount };
  for (let shown = taskCount; shown >= 1; shown--) {
    const widths = [
      ...tasks.slice(0, shown),
      ...(shown < taskCount ? [more] : []),
      ...sourceWidths,
    ];
    if (fits(widths)) return { shownTasks: shown, tasksMerged: false, sourcesMerged };
  }
  if (taskCount === 1) return { shownTasks: 1, tasksMerged: false, sourcesMerged };
  if (fits([Math.min(tasks[0], taskMin), more, ...sourceWidths])) {
    return { shownTasks: 1, tasksMerged: false, sourcesMerged };
  }
  return allInOne;
}

const sameFit = (one: ActivityTrayFit, other: ActivityTrayFit) =>
  one.shownTasks === other.shownTasks &&
  one.tasksMerged === other.tasksMerged &&
  one.sourcesMerged === other.sourcesMerged;

const pixels = (value: string) => Number.parseFloat(value) || 0;

/**
 * Reads the tray's measurements: the row's own box, and the inert `[data-tray-size]` copies of
 * each chip it may show, which keep their natural widths whatever the row shows. Undefined
 * while the row has no width, such as before it is laid out.
 */
export function measureActivityTray(row: HTMLElement): ActivityTrayMeasurements | undefined {
  const style = getComputedStyle(row);
  const available =
    row.getBoundingClientRect().width -
    pixels(style.paddingLeft) -
    pixels(style.paddingRight) -
    pixels(style.borderLeftWidth) -
    pixels(style.borderRightWidth);
  if (available <= 0) return undefined;
  const widths = (kind: string) =>
    [...row.querySelectorAll(`[data-tray-size="${kind}"]`)].map(
      (sizer) => sizer.getBoundingClientRect().width,
    );
  const firstTask = row.querySelector('[data-tray-size="task"]');
  return {
    available,
    gap: pixels(style.columnGap),
    tasks: widths("task"),
    sources: widths("source"),
    watching: widths("watching")[0] ?? 0,
    more: widths("more")[0] ?? 0,
    taskMin: firstTask ? pixels(getComputedStyle(firstTask).minWidth) : 0,
  };
}

/**
 * The tray's fit, kept current as the row resizes and its chips change. Measured after every
 * commit, before paint, so a new chip never shows at the last fit, and the commit that closes a
 * held menu fits again. The copies it measures and the row's width don't depend on the fit, so a
 * fit can't change what it measures and loop.
 */
export function useActivityTrayFit(
  row: RefObject<HTMLElement | null>,
  taskCount: number,
  compact: boolean,
  /** A menu or hover card is open on a chip: keep the fit, and fit again once it closes. */
  held: boolean,
): ActivityTrayFit {
  const [fit, setFit] = useState(() => showEverything(taskCount));
  const latest = useRef({ fit, compact, held });
  latest.current = { fit, compact, held };
  const refit = () => {
    const element = row.current;
    if (!element || latest.current.held) return;
    const measured = measureActivityTray(element);
    const next = measured
      ? fitActivityTray(measured, latest.current.compact)
      : showEverything(taskCount);
    if (sameFit(latest.current.fit, next)) return;
    latest.current = { ...latest.current, fit: next };
    setFit(next);
  };
  const refitRef = useRef(refit);
  refitRef.current = refit;
  // eslint-disable-next-line react-hooks/exhaustive-deps -- runs after every commit by design
  useLayoutEffect(() => refitRef.current());
  // The row is mounted with the hook's component, so it is there from the first effect on.
  useLayoutEffect(() => {
    const element = row.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    // A fit doesn't resize the row or the copies, so fitting in the callback can't re-trigger it.
    const observer = new ResizeObserver(() => refitRef.current());
    observer.observe(element);
    // A late web font changes the copies' widths without resizing the row.
    const sizers = element.querySelector("[data-bar-sizers]");
    if (sizers?.firstElementChild) observer.observe(sizers.firstElementChild);
    return () => observer.disconnect();
  }, [row]);
  return fit;
}
