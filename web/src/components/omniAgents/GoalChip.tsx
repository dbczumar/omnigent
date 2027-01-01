// A goal's name as a quiet chip on task rows and progress cards. While it is the
// active Tasks filter it takes a primary tint and shows a clear control.

import { Target, X } from "lucide-react";
import { cn } from "@/lib/utils";

export interface GoalChipProps {
  title: string;
  active?: boolean;
  /** Toggles the filter to this goal. Omit for a non-interactive chip. */
  onClick?: () => void;
  /** Clears the goal filter. Shown only while `active`. */
  onClear?: () => void;
  className?: string;
}

export function GoalChip({ title, active = false, onClick, onClear, className }: GoalChipProps) {
  const label = (
    <>
      <Target aria-hidden className="size-3 shrink-0" />
      <span className="max-w-[12rem] truncate">{title}</span>
    </>
  );
  const base = "inline-flex min-w-0 items-center gap-1 rounded-full text-xs leading-none";

  if (!active || !onClear) {
    if (!onClick) {
      return (
        <span className={cn(base, "bg-muted px-2 py-1 text-muted-foreground", className)}>
          {label}
        </span>
      );
    }
    return (
      <button
        type="button"
        onClick={onClick}
        aria-pressed={active}
        className={cn(
          base,
          "min-h-[44px] bg-muted px-2.5 text-muted-foreground hover:text-foreground sm:min-h-0 sm:py-1",
          className,
        )}
      >
        {label}
      </button>
    );
  }

  return (
    <span
      className={cn(
        base,
        "border border-primary/40 bg-primary/10 pl-1 pr-0.5 text-primary",
        className,
      )}
    >
      <button
        type="button"
        onClick={onClick}
        aria-pressed={active}
        className="inline-flex min-h-[44px] min-w-0 items-center gap-1 px-1.5 sm:min-h-0 sm:py-1"
      >
        {label}
      </button>
      <button
        type="button"
        onClick={onClear}
        aria-label="Clear goal filter"
        className="inline-flex size-11 shrink-0 items-center justify-center rounded-full hover:bg-primary/15 sm:size-5"
      >
        <X aria-hidden className="size-3" />
      </button>
    </span>
  );
}
