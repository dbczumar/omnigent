import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

/** The link-style action beside a send that didn't go. */
export const UNSENT_ACTION_CLASS = "h-auto px-1 text-[11px] underline underline-offset-2";

/** The status a send that didn't go reads, in the transcript and in the queue tray alike. */
export const NOT_SENT_STATUS_CLASS = "text-[11px] leading-4 text-destructive";

/**
 * Retry for a send that didn't go: one link wherever the failure shows, so it reads one way.
 *
 * @param onRetry - Sends the message again.
 * @param disabled - Whether nothing can be sent right now.
 * @param className - Extra classes, e.g. a larger tap area.
 */
export function SendRetryLink({
  onRetry,
  disabled,
  className,
}: {
  onRetry: () => void;
  disabled?: boolean;
  className?: string;
}) {
  return (
    <Button
      variant="link"
      size="xs"
      className={cn(UNSENT_ACTION_CLASS, className)}
      aria-label="Retry sending this message"
      disabled={disabled}
      onClick={onRetry}
    >
      Retry
    </Button>
  );
}
