// The tray frame alone. Screens that only show a tray import this, not ComposerTray.tsx, whose
// question tray pulls in a graph that leads back to the new-chat page.
import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/**
 * Bottom padding keeps the text above the overlap; the opaque surface keeps the tint from
 * bleeding through the surface below. One truncated line unless *wrap* is set.
 */
export function ComposerTray({
  icon,
  wrap = false,
  action,
  children,
  "data-testid": testId,
}: {
  icon: ReactNode;
  /** A control at the end of the tray, such as a close button. */
  action?: ReactNode;
  /** Show all of the text, on as many lines as it needs. */
  wrap?: boolean;
  children: ReactNode;
  "data-testid": string;
}) {
  return (
    <div
      data-testid={testId}
      className={cn(
        "composer-subagent-surface mx-3 -mb-4 flex gap-1.5 rounded-t-2xl px-4 pb-5.5 pt-1.5 text-sm text-brand-accent",
        wrap ? "items-start" : "items-center",
      )}
    >
      {/* Wrapped, the icon keeps to the first line's height. */}
      {wrap ? <span className="flex h-5 shrink-0 items-center">{icon}</span> : icon}
      <span className={cn("min-w-0", wrap ? "break-words" : "truncate", action && "flex-1")}>
        {children}
      </span>
      {action}
    </div>
  );
}
