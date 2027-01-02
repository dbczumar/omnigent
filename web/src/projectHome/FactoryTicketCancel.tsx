// Cancel a task from wherever its state changes: the header, the State picker and the Tasks row.
// The requester ends a task they filed, finishing it in the board's cancelled stage, so it lists
// under Done as Canceled.
import { BanIcon } from "lucide-react";
import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { writeErrorMessage } from "@/lib/factoryApi";
import { useTicketStateMove } from "./ticketStateMoves";

const CANCEL_REASON_MAX_CHARS = 500;

/**
 * The cancel confirm, anchored where its caller puts it: `children` is the anchor or trigger. Its
 * form mounts only while open, so a row or picker that never opens it makes no request.
 */
export function FactoryTicketCancel({
  projectId,
  ticketId,
  cancelStageId,
  isLifecycleTask = false,
  open,
  onOpenChange,
  children,
}: {
  projectId: string;
  ticketId: string;
  /** The board's cancelled end stage, or null when the viewer can't cancel this task. */
  cancelStageId: string | null;
  isLifecycleTask?: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  children: ReactNode;
}) {
  // Dismissing mid-write would unmount the form and drop its error, so the form reports its write.
  const [writing, setWriting] = useState(false);
  return (
    <Popover
      open={open}
      onOpenChange={(next) => (!next && writing ? undefined : onOpenChange(next))}
    >
      {children}
      <PopoverContent aria-label="Cancel this task?" align="end" className="w-72">
        <CancelTaskForm
          projectId={projectId}
          ticketId={ticketId}
          cancelStageId={cancelStageId}
          isLifecycleTask={isLifecycleTask}
          onDone={() => onOpenChange(false)}
          onWritingChange={setWriting}
        />
      </PopoverContent>
    </Popover>
  );
}

function CancelTaskForm({
  projectId,
  ticketId,
  cancelStageId,
  isLifecycleTask,
  onDone,
  onWritingChange,
}: {
  projectId: string;
  ticketId: string;
  cancelStageId: string | null;
  isLifecycleTask: boolean;
  onDone: () => void;
  onWritingChange: (writing: boolean) => void;
}) {
  const [reason, setReason] = useState("");
  const cancel = useTicketStateMove(projectId, ticketId, { isLifecycleTask });
  useEffect(() => onWritingChange(cancel.isPending), [cancel.isPending, onWritingChange]);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (cancel.isPending || cancelStageId === null) return;
    const why = reason.trim();
    // Async, so the toast still says it happened if the row has moved on by the time it lands.
    cancel
      .mutateAsync({
        stageId: cancelStageId,
        moveKind: "cancel",
        // The comment tells whoever works on it to stop, and why.
        comment: why ? `Canceled by its requester: ${why}` : "Canceled by its requester.",
      })
      .then(
        () => {
          toast.success("Task canceled");
          onDone();
        },
        () => undefined,
      );
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-2">
      <p className="text-sm font-medium">Cancel this task?</p>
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
          onClick={onDone}
        >
          Keep it
        </Button>
        <Button type="submit" variant="destructive" size="sm" disabled={cancel.isPending}>
          Cancel task
        </Button>
      </div>
    </form>
  );
}

/** The header's Cancel button, which opens the confirm beneath it. */
export function FactoryTicketCancelButton({
  projectId,
  ticketId,
  cancelStageId,
  disabled = false,
}: {
  projectId: string;
  ticketId: string;
  cancelStageId: string;
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <FactoryTicketCancel
      projectId={projectId}
      ticketId={ticketId}
      cancelStageId={cancelStageId}
      open={open}
      onOpenChange={setOpen}
    >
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
    </FactoryTicketCancel>
  );
}
