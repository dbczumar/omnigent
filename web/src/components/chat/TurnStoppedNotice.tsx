import { useEffect, useState } from "react";
import { Loader2Icon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { fetchServerStartedAt } from "@/lib/capabilities";
import {
  TURN_STOP_REASONS,
  turnStopCause,
  turnStoppedHeadline,
  type TurnStopCause,
} from "@/lib/turnStopReason";

/**
 * A muted line where the reply would be, for a turn that ended before the agent
 * answered, saying why in plain words and offering to pick the work back up.
 */
export function TurnStoppedNotice({
  agentName,
  lastActivityS,
  onContinue,
}: {
  agentName: string | null;
  lastActivityS: number | null;
  onContinue?: () => Promise<void>;
}) {
  const [cause, setCause] = useState<TurnStopCause>(() =>
    turnStopCause({ lastActivityS, serverStartedAtS: null }),
  );
  const [continuing, setContinuing] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    // A page loaded before a restart caches the old start time, so ask afresh.
    fetchServerStartedAt()
      .catch(() => null)
      .then((serverStartedAtS) => {
        if (live) setCause(turnStopCause({ lastActivityS, serverStartedAtS }));
      });
    return () => {
      live = false;
    };
  }, [lastActivityS]);

  const handleContinue = async () => {
    if (!onContinue || continuing) return;
    setContinuing(true);
    setFailure(null);
    try {
      await onContinue();
    } catch (error) {
      setFailure(error instanceof Error ? error.message : String(error));
      setContinuing(false);
    }
  };

  return (
    <div
      role="status"
      data-testid="turn-stopped-notice"
      data-stop-cause={cause}
      className="mt-2 flex w-full flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-border border-dashed bg-muted/30 px-3 py-2 text-sm text-muted-foreground"
    >
      <div className="min-w-0 flex-1 basis-56">
        <p className="font-medium text-foreground">{turnStoppedHeadline(agentName)}</p>
        <p data-testid="turn-stopped-reason">{TURN_STOP_REASONS[cause].reason}</p>
        {failure && (
          <p role="alert" className="text-destructive">
            {failure}
          </p>
        )}
      </div>
      {onContinue && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          className="min-h-11 md:min-h-8"
          data-testid="turn-stopped-continue"
          disabled={continuing}
          onClick={(event) => {
            // The bubble toggles its actions on click.
            event.stopPropagation();
            void handleContinue();
          }}
        >
          {continuing && <Loader2Icon aria-hidden="true" className="animate-spin" />}
          Continue
        </Button>
      )}
    </div>
  );
}
