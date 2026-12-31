// The pieces of the details card that the session row and an agent's card share.
// The surface and text classes are the card's exact look, so both cards stay in step.

import {
  cloneElement,
  createElement,
  isValidElement,
  type ReactElement,
  type ReactNode,
} from "react";
import type { LucideIcon } from "lucide-react";

export const SESSION_CARD_SURFACE_CLASS =
  "menu-surface flex w-72 max-w-[calc(100vw-2rem)] flex-col items-stretch rounded-lg p-2.5 text-sm text-popover-foreground whitespace-normal shadow-menu ring-0";

export const SESSION_CARD_TITLE_CLASS = "sidebar-compact-text line-clamp-3 font-medium";

export const SESSION_CARD_LINE_CLASS =
  "mt-1 flex items-center gap-1.5 text-sm text-muted-foreground";

/**
 * A label-left, value-right row. A `suffix` stays visible when a long value truncates. The icon is
 * a Lucide icon, or an element such as a harness's own logo that takes the row's icon size.
 */
export function SessionCardDetail({
  label,
  icon,
  testId,
  suffix,
  children,
}: {
  label: string;
  icon: LucideIcon | ReactElement<{ className?: string }>;
  testId: string;
  suffix?: ReactNode;
  children: ReactNode;
}) {
  const iconClassName = "size-3.5 shrink-0 text-muted-foreground";
  return (
    <div data-testid={testId} className="flex items-center justify-between gap-3 text-sm">
      <span className="shrink-0 text-muted-foreground">{label}</span>
      <span className="flex min-w-0 items-center gap-1.5">
        {isValidElement<{ className?: string }>(icon)
          ? cloneElement(icon, { className: iconClassName })
          : createElement(icon, { "aria-hidden": true, className: iconClassName })}
        <span className="truncate">{children}</span>
        {suffix && <span className="shrink-0 text-muted-foreground">{suffix}</span>}
      </span>
    </div>
  );
}

/** The divider-topped group holding a card's label/value rows. */
export function SessionCardDetailsBlock({ children }: { children: ReactNode }) {
  return <div className="mt-2.5 flex flex-col gap-1 border-t border-border pt-2.5">{children}</div>;
}
