import { SignalIcon } from "lucide-react";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { isUrgent, TICKET_PRIORITIES, type TicketPriority } from "@/lib/ticketPriority";
import { cn } from "@/lib/utils";

/** The red mark an Urgent task's row carries; nothing for other levels. */
export function UrgentMark({
  priority,
  className,
}: {
  priority: TicketPriority | null | undefined;
  className?: string;
}) {
  if (!isUrgent(priority)) return null;
  return (
    <span
      data-testid="urgent-mark"
      className={cn(
        "inline-flex shrink-0 items-center rounded px-1.5 py-0.5 text-[11px] font-medium",
        "bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300",
        className,
      )}
    >
      Urgent
    </span>
  );
}

export interface PrioritySelectProps {
  value: TicketPriority;
  onChange: (priority: TicketPriority) => void;
  disabled?: boolean;
  /** Levels the viewer may pick; others show but can't be chosen. All by default. */
  canPick?: (priority: TicketPriority) => boolean;
  size?: "sm" | "default";
  className?: string;
  /** Draw the list solid on a phone, for a picker that opens over a form. */
  opaqueMenu?: boolean;
  "data-testid"?: string;
}

/** A Priority picker: none, Urgent, High, Medium, Low. */
export function PrioritySelect({
  value,
  onChange,
  disabled,
  canPick,
  size,
  className,
  opaqueMenu,
  "data-testid": testId = "priority-select",
}: PrioritySelectProps) {
  return (
    <Select
      value={value}
      disabled={disabled}
      onValueChange={(next) => onChange(next as TicketPriority)}
    >
      <SelectTrigger aria-label="Priority" data-testid={testId} size={size} className={className}>
        <SignalIcon className="size-4 text-muted-foreground" />
        <SelectValue />
      </SelectTrigger>
      <SelectContent position="popper" opaque={opaqueMenu}>
        {TICKET_PRIORITIES.map((option) => (
          <SelectItem
            key={option.value}
            value={option.value}
            disabled={canPick ? option.value !== value && !canPick(option.value) : false}
            data-testid={`${testId}-${option.value}`}
            className={isUrgent(option.value) ? "text-red-700 dark:text-red-300" : undefined}
          >
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
