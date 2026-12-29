// Cancel in a task's header: its requester ends a task they filed, finishing it in the
// board's cancelled stage, so it lists under Done as Canceled.
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { BanIcon } from "lucide-react";
import { type FormEvent, useId, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { factoryKeys, type FactoryStage, updateTicket, writeErrorMessage } from "@/lib/factoryApi";
import { globalTaskKeys } from "@/lib/globalTasksApi";

const CANCEL_REASON_MAX_CHARS = 500;

/** The cancel request's key, so the panel's other stage moves wait while one is sent. */
export function cancelTicketMutationKey(projectId: string, ticketId: string) {
  return [...factoryKeys.ticket(projectId, ticketId), "cancel"] as const;
}

export function FactoryTicketCancel({
  projectId,
  ticketId,
  cancelStage,
  disabled = false,
}: {
  projectId: string;
  ticketId: string;
  /** The board's cancelled end stage. */
  cancelStage: FactoryStage;
  disabled?: boolean;
}) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const headingId = useId();
  const cancel = useMutation({
    mutationKey: cancelTicketMutationKey(projectId, ticketId),
    mutationFn: (why: string) =>
      updateTicket(projectId, ticketId, {
        stage_id: cancelStage.id,
        // The comment tells whoever works on it to stop, and why.
        comment: why ? `Canceled by its requester: ${why}` : "Canceled by its requester.",
      }),
    onSuccess: () => {
      // Cancel leaves the header with the task, so the toast says it happened.
      toast.success("Task canceled");
      setOpen(false);
      setReason("");
      void queryClient.invalidateQueries({ queryKey: factoryKeys.ticket(projectId, ticketId) });
      void queryClient.invalidateQueries({ queryKey: factoryKeys.board(projectId) });
      void queryClient.invalidateQueries({ queryKey: globalTaskKeys.all });
    },
  });

  function close(next: boolean) {
    if (cancel.isPending) return;
    if (next) cancel.reset();
    setOpen(next);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!cancel.isPending) cancel.mutate(reason.trim());
  }

  return (
    <Popover open={open} onOpenChange={close}>
      <PopoverTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label="Cancel task"
          title="Cancel task"
          data-testid="factory-ticket-cancel"
          className="shrink-0 text-muted-foreground"
          disabled={disabled}
        >
          <BanIcon />
        </Button>
      </PopoverTrigger>
      <PopoverContent aria-labelledby={headingId} align="end" className="w-72">
        <form onSubmit={submit} className="flex flex-col gap-2">
          <p id={headingId} className="text-sm font-medium">
            Cancel this task?
          </p>
          <p className="text-xs text-muted-foreground">
            Work on it stops, and it moves to Done as Canceled. You can reopen it later.
          </p>
          <Input
            aria-label="Why cancel it? (optional)"
            placeholder="Why cancel it? (optional)"
            value={reason}
            maxLength={CANCEL_REASON_MAX_CHARS}
            autoFocus
            onChange={(event) => setReason(event.target.value)}
          />
          {cancel.isError && (
            <p role="alert" className="text-xs text-destructive">
              {writeErrorMessage(cancel.error)}
            </p>
          )}
          <div className="flex justify-end gap-1.5">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={cancel.isPending}
              onClick={() => close(false)}
            >
              Keep it
            </Button>
            <Button type="submit" variant="destructive" size="sm" disabled={cancel.isPending}>
              Cancel task
            </Button>
          </div>
        </form>
      </PopoverContent>
    </Popover>
  );
}
