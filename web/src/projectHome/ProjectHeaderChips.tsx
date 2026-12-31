import { CalendarIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import { FactoryAvatar } from "./FactoryAvatar";
import { personName } from "./factoryTicketLabels";
import { parseTargetDate, targetDateChipLabel } from "./projectTargetDate";

export const CHIP_CLASS =
  "inline-flex h-6 min-w-0 shrink items-center gap-1 rounded-full border px-2 text-xs text-muted-foreground [&_svg]:size-3 [&_svg]:shrink-0";

/**
 * The project's quiet facts beside its title: the target date with time left, and the person
 * who leads it. A project has no status of its own, so none shows here.
 */
export function ProjectHeaderChips({
  targetDate,
  leadId,
  now,
  collapsed = false,
}: {
  /** The stored `config.target_date`; anything but a `YYYY-MM-DD` day shows no chip. */
  targetDate: unknown;
  /** The accountable person's user id (the owner unless they named another); `null` hides it. */
  leadId: string | null;
  /** The clock, for tests. */
  now?: Date;
  /** The header can't fit even truncated labels, so each chip shows only its icon. */
  collapsed?: boolean;
}) {
  const labelClass = cn("truncate", collapsed && "max-w-0");
  const target = parseTargetDate(targetDate);
  const lead = leadId === null ? null : personName(leadId);
  if (target === null && lead === null) return null;
  return (
    // Each chip truncates down to its icon; past that the row clips them, and what it clips
    // counts against the header's fit.
    <div
      className="flex min-w-0 items-center gap-1.5 overflow-x-clip"
      data-testid="project-header-chips"
      data-fit-squeeze
    >
      {target !== null && (
        <span
          className={cn(CHIP_CLASS, "min-w-9")}
          title={`Target date: ${target.toLocaleDateString(undefined, { dateStyle: "long" })}`}
          data-testid="project-target-date"
        >
          <CalendarIcon aria-hidden />
          <span className={labelClass} data-fit-squeeze data-fit-give>
            {targetDateChipLabel(target, now)}
          </span>
        </span>
      )}
      {lead !== null && leadId !== null && (
        <span
          className={cn(CHIP_CLASS, "max-w-48 min-w-8 pl-0.5")}
          title={`Project lead: ${lead}`}
          aria-label={`Project lead: ${lead}`}
          data-testid="project-lead-chip"
        >
          <FactoryAvatar name={lead} colorKey={leadId} className="size-4 text-[0.5rem]" />
          <span className={labelClass} data-fit-squeeze data-fit-give>
            {lead.split(" ", 1)[0]} leads
          </span>
        </span>
      )}
    </div>
  );
}
