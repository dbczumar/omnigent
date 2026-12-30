import { createContext, useContext, useEffect, useState } from "react";
import { Loader2Icon } from "lucide-react";

/**
 * Which stop marker may offer Continue, and what Continue does. Only the newest stop,
 * once the session is idle, can pick the work back up; older stops stay a plain line.
 */
export interface StoppedTurnContinue {
  itemId: string;
  onContinue: () => Promise<void>;
}

const StoppedTurnContinueContext = createContext<StoppedTurnContinue | null>(null);

export const StoppedTurnContinueProvider = StoppedTurnContinueContext.Provider;

const NO_STOPPED_RESPONSES: ReadonlySet<string> = new Set();
const StoppedResponsesContext = createContext<ReadonlySet<string>>(NO_STOPPED_RESPONSES);

/** Response ids of turns the person stopped, each followed by its Stopped line. */
export const StoppedResponsesProvider = StoppedResponsesContext.Provider;

/** Whether the person stopped this turn, so its Stopped line already says how it ended. */
export function useStoppedByPerson(responseId: string): boolean {
  return useContext(StoppedResponsesContext).has(responseId);
}

/** A quiet line where a turn the person stopped ended, kept with the steps it ran. */
export function StoppedTurnLine({ itemId }: { itemId: string }) {
  const resume = useContext(StoppedTurnContinueContext);
  const [continuing, setContinuing] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const onContinue = resume?.itemId === itemId ? resume.onContinue : null;
  const offered = onContinue !== null;

  // The offer lapses once the turn resumes or the send is queued, so a later offer starts fresh.
  useEffect(() => {
    if (!offered) setContinuing(false);
  }, [offered]);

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
      data-testid="turn-stopped-by-you"
      className="my-1 flex flex-wrap items-center gap-x-1.5 text-muted-foreground text-sm"
    >
      <span>Stopped</span>
      {onContinue && (
        <>
          <span aria-hidden="true">·</span>
          <button
            type="button"
            data-testid="turn-stopped-by-you-continue"
            disabled={continuing}
            className="inline-flex min-h-11 items-center gap-1 rounded px-1 font-medium text-foreground underline-offset-4 hover:underline disabled:opacity-60 md:min-h-0"
            onClick={(event) => {
              // The bubble toggles its actions on click.
              event.stopPropagation();
              void handleContinue();
            }}
          >
            {continuing && <Loader2Icon aria-hidden="true" className="size-3.5 animate-spin" />}
            Continue
          </button>
        </>
      )}
      {failure && (
        <span role="alert" className="basis-full text-destructive">
          {failure}
        </span>
      )}
    </div>
  );
}
