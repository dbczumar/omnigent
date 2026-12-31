import { type RefObject, useEffect, useLayoutEffect, useRef, useState } from "react";

/** Whether *el*'s text overflows its clamp: lines past a line clamp, or width past a truncate. */
function overflows(el: HTMLElement): boolean {
  return el.scrollHeight > el.clientHeight + 1 || el.scrollWidth > el.clientWidth + 1;
}

/** Whether a cut Markdown prefix leaves no code span, bold or link open, which would show raw. */
function balanced(prefix: string): boolean {
  const count = (pattern: RegExp) => (prefix.match(pattern) ?? []).length;
  return count(/`/g) % 2 === 0 && count(/\*\*/g) % 2 === 0 && count(/\[/g) <= count(/\]/g);
}

/**
 * As many whole words of *text* as fit *el*'s clamp before "…", or *text* when it all fits.
 * Measured on a hidden copy of *el* at its current width.
 */
function wordsThatFit(el: HTMLElement, text: string): string {
  const probe = el.cloneNode(false) as HTMLElement;
  probe.removeAttribute("id");
  probe.removeAttribute("data-testid");
  probe.setAttribute("aria-hidden", "true");
  Object.assign(probe.style, {
    position: "absolute",
    visibility: "hidden",
    pointerEvents: "none",
    width: `${el.getBoundingClientRect().width}px`,
  });
  el.after(probe);
  try {
    probe.textContent = text;
    if (!overflows(probe)) return text;
    const words = text.trim().split(/\s+/);
    const prefix = (n: number) => words.slice(0, n).join(" ");
    // The most words whose "…" still fits.
    let lo = 0;
    let hi = words.length - 1;
    while (lo < hi) {
      const mid = Math.ceil((lo + hi) / 2);
      probe.textContent = `${prefix(mid)}…`;
      if (overflows(probe)) hi = mid - 1;
      else lo = mid;
    }
    while (lo > 0 && !balanced(prefix(lo))) lo -= 1;
    // A first word too long for the clamp keeps the CSS cut.
    return lo === 0 ? text : `${prefix(lo).replace(/[\s.,;:]+$/, "")}…`;
  } finally {
    probe.remove();
  }
}

/** The width a ResizeObserver entry reports, as getBoundingClientRect measures it. */
function borderWidth(entry: ResizeObserverEntry): number {
  return entry.borderBoxSize?.[0]?.inlineSize ?? entry.contentRect.width;
}

/**
 * Text for an element that clamps with CSS, cut instead after the last whole word that fits,
 * since a CSS line clamp or truncate puts its "…" mid-word. Attach `ref` to the element that
 * holds the text; when a renderer inside it carries the clamp, `measure` finds that element.
 * While `cut`, show `shown` hidden from screen readers, and the whole text to them alone.
 *
 * Each new text or width first renders whole, so the element is measured at the width the
 * whole text takes, then renders cut, before the browser paints either. A renderer given
 * `shown` must take it in the same commit (keyed by it, say), not after a throttle.
 */
export function useWordClamp<T extends HTMLElement>(
  text: string,
  {
    enabled = true,
    measure,
  }: { enabled?: boolean; measure?: (host: T) => HTMLElement | null } = {},
): { ref: RefObject<T | null>; shown: string; cut: boolean } {
  const ref = useRef<T>(null);
  const [resizes, setResizes] = useState(0);
  const [fit, setFit] = useState<{ text: string; resizes: number; shown: string } | null>(null);
  // Widths the element takes whole and cut: a resize to either is this hook's own doing.
  const ownWidths = useRef<number[]>([]);
  const measureRef = useRef(measure);
  measureRef.current = measure;

  useEffect(() => {
    const host = ref.current;
    if (!enabled || !host || typeof ResizeObserver === "undefined") return;
    const resized = () => setResizes((n) => n + 1);
    const observer = new ResizeObserver(([entry]) => {
      const width = borderWidth(entry);
      if (!ownWidths.current.some((own) => Math.abs(own - width) <= 1)) resized();
    });
    observer.observe(host);
    // A cut element can be narrower than its room, so only the window says the room grew.
    window.addEventListener("resize", resized);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", resized);
    };
  }, [enabled]);

  const settled = enabled && fit !== null && fit.text === text && fit.resizes === resizes;

  useLayoutEffect(() => {
    const host = ref.current;
    if (!enabled || !host) {
      // Nothing is watched while off, so a cut kept from before would be for an old width.
      setFit(null);
      return;
    }
    if (!settled) {
      // Rendered whole: measure, then render the cut.
      const el = measureRef.current ? measureRef.current(host) : host;
      ownWidths.current = [host.getBoundingClientRect().width];
      setFit({ text, resizes, shown: el ? wordsThatFit(el, text) : text });
    } else {
      ownWidths.current.push(host.getBoundingClientRect().width);
    }
  }, [enabled, settled, text, resizes]);

  const shown = settled ? fit.shown : text;
  return { ref, shown, cut: shown !== text };
}
