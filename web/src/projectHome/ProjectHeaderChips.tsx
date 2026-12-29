import { CalendarIcon, CrownIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import { parseTargetDate, targetDateChipLabel } from "./projectTargetDate";
import { useFactoryLead } from "./useFactoryLead";

const CHIP_CLASS =
  "inline-flex h-6 min-w-0 shrink items-center gap-1 rounded-full border px-2 text-xs text-muted-foreground [&_svg]:size-3 [&_svg]:shrink-0";

/**
 * The project's quiet facts beside its title: the target date with time left, and its Lead.
 * A project has no status of its own, so none shows here.
 */
export function ProjectHeaderChips({
  projectId,
  targetDate,
  now,
}: {
  projectId: string;
  /** The stored `config.target_date`; anything but a `YYYY-MM-DD` day shows no chip. */
  targetDate: unknown;
  /** The clock, for tests. */
  now?: Date;
}) {
  const { lead } = useFactoryLead(projectId);
  const target = parseTargetDate(targetDate);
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
      {lead !== null && (
        <span
          className={cn(CHIP_CLASS, "max-w-40")}
          title={`Project lead: ${lead.name}`}
          aria-label={`Project lead: ${lead.name}`}
          data-testid="project-lead-chip"
        >
          <CrownIcon aria-hidden />
          <span className="truncate">{lead.name}</span>
        </span>
      )}
    </div>
  );
}
