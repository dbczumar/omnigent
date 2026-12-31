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
}: {
  /** The stored `config.target_date`; anything but a `YYYY-MM-DD` day shows no chip. */
  targetDate: unknown;
  /** The accountable person's user id (the owner unless they named another); `null` hides it. */
  leadId: string | null;
  /** The clock, for tests. */
  now?: Date;
}) {
  const target = parseTargetDate(targetDate);
  const lead = leadId === null ? null : personName(leadId);
  if (target === null && lead === null) return null;
  return (
    <div className="flex min-w-0 items-center gap-1.5" data-testid="project-header-chips">
      {target !== null && (
        <span
          className={CHIP_CLASS}
          title={`Target date: ${target.toLocaleDateString(undefined, { dateStyle: "long" })}`}
          data-testid="project-target-date"
        >
          <CalendarIcon aria-hidden />
          <span className="truncate">{targetDateChipLabel(target, now)}</span>
        </span>
      )}
      {lead !== null && leadId !== null && (
        <span
          className={cn(CHIP_CLASS, "max-w-48 pl-0.5")}
          title={`Project lead: ${lead}`}
          aria-label={`Project lead: ${lead}`}
          data-testid="project-lead-chip"
        >
          <FactoryAvatar name={lead} colorKey={leadId} className="size-4 text-[0.5rem]" />
          <span className="truncate">{lead.split(" ", 1)[0]} leads</span>
        </span>
      )}
    </div>
  );
}
