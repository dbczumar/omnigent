import { CircleDashedIcon } from "lucide-react";

import { cn } from "@/lib/utils";

export type RowState = "needs-you" | "in-progress" | "to-do" | "done" | "canceled";

/** A row's or group's colored state icon. */
export function TaskStateIcon({
  state,
  className,
  label,
  decorative = false,
}: {
  state: RowState;
  className?: string;
  /** Read in place of the state's name, as "Finished" for a card's finished sub-task. */
  label?: string;
  /** Hidden from assistive tech, for a state the text beside it already names. */
  decorative?: boolean;
}) {
  const icon = cn("size-[15px] shrink-0", className);
  const named = (name: string) =>
    decorative ? { "aria-hidden": true } : { "aria-label": name, role: "img" };
  if (state === "needs-you")
    return (
      <svg viewBox="0 0 16 16" className={icon} {...named("Needs you")}>
        <circle cx="8" cy="8" r="6.25" fill="none" stroke="var(--primary)" strokeWidth="1.5" />
        <circle cx="8" cy="8" r="3" fill="var(--primary)" />
      </svg>
    );
  if (state === "in-progress")
    return (
      <svg viewBox="0 0 16 16" className={icon} {...named("In progress")}>
        <circle cx="8" cy="8" r="6.25" fill="none" stroke="var(--status-blue)" strokeWidth="1.5" />
        <path d="M8 3.5a4.5 4.5 0 0 1 0 9z" fill="var(--status-blue)" />
      </svg>
    );
  if (state === "to-do")
    // The board's own To do icon, so work nobody has picked up reads the same everywhere.
    return <CircleDashedIcon className={cn(icon, "text-muted-foreground")} {...named("To do")} />;
  if (state === "canceled")
    return (
      <svg viewBox="0 0 16 16" className={icon} {...named("Canceled")}>
        <circle cx="8" cy="8" r="7" fill="var(--muted-foreground)" />
        <path
          d="m5.5 5.5 5 5m0-5-5 5"
          fill="none"
          stroke="var(--background)"
          strokeWidth="1.6"
          strokeLinecap="round"
        />
      </svg>
    );
  return (
    <svg viewBox="0 0 16 16" className={icon} {...named(label ?? "Done")}>
      <circle cx="8" cy="8" r="7" fill="var(--status-green)" />
      <path
        d="m5 8.2 2 2 4-4.2"
        fill="none"
        stroke="var(--background)"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
