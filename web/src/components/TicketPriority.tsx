import { useMutation, useQueryClient } from "@tanstack/react-query";
import { SignalIcon } from "lucide-react";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  canEditBoard,
  canManageShares,
  factoryKeys,
  type Ticket,
  updateTicket,
} from "@/lib/factoryApi";
import { globalTaskKeys } from "@/lib/globalTasksApi";
import {
  isUrgent,
  priorityLabel,
  priorityLevel,
  priorityName,
  TICKET_PRIORITIES,
  type TicketPriority,
} from "@/lib/ticketPriority";
import { requestUrgentNoticePermission } from "@/lib/urgentNotices";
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

export interface TicketPriorityFieldProps {
  projectId: string;
  ticket: Ticket;
  /** The viewer's level on the board; below Editor the priority only reads. */
  level: number;
  size?: "sm" | "default";
}

/**
 * A task's priority on its detail, saved as it's picked. An Editor may only raise a task to
 * Urgent, as the server allows; other changes are a Manager's. A refusal still shows here.
 */
export function TicketPriorityField({
  projectId,
  ticket,
  level,
  size = "sm",
}: TicketPriorityFieldProps) {
  const queryClient = useQueryClient();
  const current = priorityName(ticket.priority);
  const manager = canManageShares(level);
  const save = useMutation({
    mutationFn: (priority: TicketPriority) =>
      updateTicket(projectId, ticket.id, { priority: priorityLevel(priority) }),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: factoryKeys.ticket(projectId, ticket.id) }),
        queryClient.invalidateQueries({ queryKey: factoryKeys.board(projectId) }),
        queryClient.invalidateQueries({ queryKey: globalTaskKeys.all }),
      ]);
    },
  });
  if (!canEditBoard(level)) {
    return (
      <span data-testid="ticket-priority" className="flex items-center gap-1.5">
        {priorityLabel(current)}
        <UrgentMark priority={current} />
      </span>
    );
  }
  return (
    <span className="flex min-w-0 flex-col gap-1">
      <PrioritySelect
        value={save.isPending && save.variables ? save.variables : current}
        size={size}
        disabled={save.isPending}
        canPick={(next) => manager || next === "urgent"}
        data-testid="ticket-priority"
        onChange={(next) => {
          if (next === current) return;
          if (next === "urgent") requestUrgentNoticePermission();
          save.mutate(next);
        }}
      />
      {save.error && (
        <span role="alert" className="text-xs text-destructive">
          {save.error instanceof Error ? save.error.message : "Couldn't change the priority"}
        </span>
      )}
    </span>
  );
}
