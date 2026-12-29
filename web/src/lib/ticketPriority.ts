/** A ticket's priority as the Factory API names it; 0 in storage is `none`. */
export type TicketPriority = "none" | "urgent" | "high" | "medium" | "low";

/** The picker's choices, in the order they're offered. */
export const TICKET_PRIORITIES: readonly { value: TicketPriority; label: string }[] = [
  { value: "none", label: "No priority" },
  { value: "urgent", label: "Urgent" },
  { value: "high", label: "High" },
  { value: "medium", label: "Medium" },
  { value: "low", label: "Low" },
];

const RANKS: Record<TicketPriority, number> = { urgent: 1, high: 2, medium: 3, low: 4, none: 5 };

/** Where a priority sorts: Urgent, High, Medium, Low, then none (or an older server's absent field). */
export function priorityRank(priority: TicketPriority | null | undefined): number {
  return (priority && RANKS[priority]) || RANKS.none;
}

export function priorityLabel(priority: TicketPriority | null | undefined): string {
  return TICKET_PRIORITIES.find((option) => option.value === priority)?.label ?? "No priority";
}

export function isUrgent(priority: TicketPriority | null | undefined): boolean {
  return priority === "urgent";
}
