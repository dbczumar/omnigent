// Needs you: deletions an agent asked the person to confirm. The agent kept working; nothing
// is deleted until the person chooses Delete here or in the chat card.

import { Trash2Icon } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  useDecideDeleteConfirmation,
  usePendingDeleteConfirmations,
} from "@/hooks/useDeleteConfirmations";
import type { DeleteConfirmation } from "@/lib/deleteConfirmationsApi";
import { cn } from "@/lib/utils";

const TARGET_HEADING: Record<DeleteConfirmation["target"], string> = {
  goal: "Delete this goal?",
  skill: "Delete this skill for everyone?",
};

/** Phone buttons meet the 44px touch floor; the desktop keeps the compact size. */
const TOUCH_TARGET_CLASS = "min-h-[44px] sm:min-h-0";

function PendingDeletionRow({ confirmation }: { confirmation: DeleteConfirmation }) {
  const decide = useDecideDeleteConfirmation();
  return (
    <li
      className="flex flex-wrap items-start gap-x-3 gap-y-2 rounded-lg border border-border bg-muted/30 px-3 py-2.5 text-sm"
      data-testid="pending-deletion"
    >
      <Trash2Icon aria-hidden className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
      <div className="min-w-0 flex-1">
        <h3 className="font-medium text-foreground">{TARGET_HEADING[confirmation.target]}</h3>
        <p className="mt-0.5 break-words text-muted-foreground">{confirmation.name}</p>
        {decide.isError ? (
          <p role="alert" className="mt-1 text-destructive">
            Couldn't answer it. Try again.
          </p>
        ) : null}
      </div>
      <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
        <Button
          size="sm"
          variant="destructive"
          className={TOUCH_TARGET_CLASS}
          disabled={decide.isPending}
          onClick={() => decide.mutate({ id: confirmation.id, decision: "approve" })}
        >
          Delete
        </Button>
        <Button
          size="sm"
          variant="outline"
          className={TOUCH_TARGET_CLASS}
          disabled={decide.isPending}
          onClick={() => decide.mutate({ id: confirmation.id, decision: "deny" })}
        >
          Keep it
        </Button>
      </div>
    </li>
  );
}

/** The person's pending deletions, optionally only one agent's; nothing when there are none. */
export function PendingDeletionsSection({
  agentId,
  className,
}: {
  agentId?: string;
  className?: string;
}) {
  const pending = usePendingDeleteConfirmations();
  const items = (pending.data ?? []).filter(
    (item) => agentId === undefined || item.agent_id === agentId,
  );
  if (items.length === 0) return null;
  return (
    <section aria-label="Deletions waiting on you" className={cn("flex flex-col gap-2", className)}>
      <ul className="m-0 flex list-none flex-col gap-2 p-0">
        {items.map((item) => (
          <PendingDeletionRow key={item.id} confirmation={item} />
        ))}
      </ul>
    </section>
  );
}
