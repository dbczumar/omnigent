// An Omni Agent rewrites its own mandate without asking, so its project keeps every change.
// Each is shown as a diff against the text before it; a Manager can undo one or put an
// earlier version back. The server decides who may restore.

import { Button } from "@/components/ui/button";
import { writeErrorMessage, type MandateRevision } from "@/lib/factoryApi";
import { relativeTime } from "@/lib/relativeTime";
import { TextLineDiff } from "./TextLineDiff";
import { sameMandate } from "./mandateText";

/** Who made a change, in words, e.g. "The agent (Lead)" or "Restored by alice@example.com". */
export function revisionAuthor(revision: MandateRevision): string {
  switch (revision.via) {
    case "session":
      return revision.role ? `The agent (${revision.role})` : "The agent";
    case "restore":
      return revision.user_id ? `Restored by ${revision.user_id}` : "Restored";
    case "person":
      return revision.user_id ?? "A person";
    default:
      return "Unknown";
  }
}

function changedWhen(revision: MandateRevision): string {
  const when = relativeTime(revision.at * 1000);
  if (!when) return "";
  return when === "now" ? "just now" : `${when} ago`;
}

export function MandateHistory({
  revisions,
  current,
  canRestore,
  restoring,
  blocked,
  error,
  onRestore,
}: {
  /** Newest first, as the server lists them; the last may be the baseline. */
  revisions: MandateRevision[];
  /** The mandate as the dialog has it now. */
  current: string;
  canRestore: boolean;
  restoring: boolean;
  /** Unsaved edits a restore would replace. */
  blocked: boolean;
  error: unknown;
  onRestore: (revision: MandateRevision) => void;
}) {
  const changes = revisions
    .map((revision, index) => ({ revision, before: revisions[index + 1] }))
    .filter(({ revision }) => revision.via !== "baseline");
  if (changes.length === 0) return null;
  return (
    <section aria-label="Change history" className="flex flex-col gap-2">
      <h3 className="text-sm font-medium">Change history</h3>
      <p className="text-sm text-muted-foreground">
        The agent updates its own mandate as it learns. Every change is kept here
        {canRestore ? ", and you can undo any of them." : "."}
      </p>
      {canRestore && blocked && (
        <p className="text-sm text-muted-foreground">
          Save or cancel your edits before restoring a version.
        </p>
      )}
      {error !== null && (
        <p role="alert" className="text-sm text-destructive">
          {writeErrorMessage(error)}
        </p>
      )}
      <ol className="flex flex-col gap-2">
        {changes.map(({ revision, before }, index) => {
          // Only the newest change can be the mandate as it stands; undoing it goes back one.
          const isCurrent = index === 0 && sameMandate(revision.text, current);
          const unchanged = sameMandate(revision.text, current);
          const undoTo = before;
          return (
            <li
              key={revision.id}
              aria-label={`Change by ${revisionAuthor(revision)}`}
              className="flex flex-col gap-2 rounded-lg border border-border p-2.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-sm">
                  <span className="font-medium">{revisionAuthor(revision)}</span>
                  <span className="text-muted-foreground"> · {changedWhen(revision)}</span>
                  {isCurrent && <span className="text-muted-foreground"> · current</span>}
                </p>
                {canRestore && (
                  <div className="flex shrink-0 gap-1">
                    {isCurrent && undoTo !== undefined && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={restoring || blocked}
                        onClick={() => onRestore(undoTo)}
                      >
                        Undo
                      </Button>
                    )}
                    {!unchanged && (
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        disabled={restoring || blocked}
                        onClick={() => onRestore(revision)}
                      >
                        Restore this version
                      </Button>
                    )}
                  </div>
                )}
              </div>
              {before === undefined ? (
                <p className="text-sm text-muted-foreground">
                  Earlier versions are no longer kept.
                </p>
              ) : (
                <TextLineDiff
                  before={before.text}
                  after={revision.text}
                  testId="factory-mandate-history-diff"
                />
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
