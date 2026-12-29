// An Omni Agent adds and changes its own roles without asking, so its project keeps every
// change. A Manager sees each one against the version before it and can undo it or put an
// earlier version back; undoing the agent's add retires the role. The server decides who
// may restore.

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import {
  factoryKeys,
  listRoleHistory,
  restoreRoleRevision,
  writeErrorMessage,
  type RoleRevision,
} from "@/lib/factoryApi";
import { isRetryableRequestError } from "@/lib/queryRetry";
import { relativeTime } from "@/lib/relativeTime";
import { revisionAuthor } from "./MandateHistory";
import { TextLineDiff } from "./TextLineDiff";
import { sameMandate } from "./mandateText";

function changedWhen(revision: RoleRevision): string {
  const when = relativeTime(revision.at * 1000);
  if (!when) return "";
  return when === "now" ? "just now" : `${when} ago`;
}

function sameRole(a: RoleRevision, b: RoleRevision): boolean {
  return a.present === b.present && a.name === b.name && sameMandate(a.text, b.text);
}

/** What a change did to the role, in words. */
export function roleChangeSummary(revision: RoleRevision, before?: RoleRevision): string {
  if (!revision.present) return "Retired the role";
  if (before === undefined) return "Changed the role";
  if (!before.present) return before.name === null ? "Added the role" : "Brought the role back";
  if (before.name !== revision.name) return `Renamed from ${before.name} to ${revision.name}`;
  return "Changed the instructions";
}

export function RoleHistory({
  revisions,
  canRestore,
  restoring,
  blocked,
  error,
  onRestore,
}: {
  /** One role's revisions, newest first, as the server lists them. */
  revisions: RoleRevision[];
  canRestore: boolean;
  restoring: boolean;
  /** Unsaved edits a restore would replace. */
  blocked: boolean;
  error: unknown;
  onRestore: (revision: RoleRevision) => void;
}) {
  const changes = revisions
    .map((revision, index) => ({ revision, before: revisions[index + 1] }))
    .filter(({ revision }) => revision.via !== "baseline");
  if (changes.length === 0) return null;
  const newest = revisions[0];
  return (
    <section aria-label="Role change history" className="flex flex-col gap-2">
      <h3 className="text-sm font-medium">Change history</h3>
      <p className="text-sm text-muted-foreground">
        The agent adds and changes its roles as it works. Every change is kept here
        {canRestore ? ", and you can undo any of them." : "."}
      </p>
      {canRestore && blocked && (
        <p className="text-sm text-muted-foreground">
          Save or discard your edits before restoring a version.
        </p>
      )}
      {error !== null && (
        <p role="alert" className="text-sm text-destructive">
          {writeErrorMessage(error)}
        </p>
      )}
      <ol className="flex flex-col gap-2">
        {changes.map(({ revision, before }, index) => {
          const isCurrent = index === 0;
          const unchanged = sameRole(revision, newest);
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
                    {isCurrent && before !== undefined && (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        disabled={restoring || blocked}
                        onClick={() => onRestore(before)}
                      >
                        Undo
                      </Button>
                    )}
                    {!unchanged && revision.present && (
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
              <p className="text-sm text-muted-foreground">{roleChangeSummary(revision, before)}</p>
              {before === undefined ? (
                <p className="text-sm text-muted-foreground">
                  Earlier versions are no longer kept.
                </p>
              ) : (
                revision.present &&
                !sameMandate(before.text, revision.text) && (
                  <TextLineDiff
                    before={before.text}
                    after={revision.text}
                    testId="factory-role-history-diff"
                  />
                )
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

/** One role's history, read from the project's; nothing shows where none is kept. */
export function RoleHistoryPanel({
  projectId,
  identityId,
  canRestore,
  blocked,
}: {
  projectId: string;
  identityId: string;
  canRestore: boolean;
  blocked: boolean;
}) {
  const queryClient = useQueryClient();
  const historyKey = factoryKeys.roleHistory(projectId);
  const history = useQuery({
    queryKey: historyKey,
    queryFn: () => listRoleHistory(projectId),
    staleTime: 0,
    // An ordinary project or an older server answers with a lasting refusal.
    retry: (failures, error) => failures < 3 && isRetryableRequestError(error),
  });
  const restore = useMutation({
    mutationFn: (revision: RoleRevision) => restoreRoleRevision(projectId, revision.id),
    onSettled: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: historyKey }),
        queryClient.invalidateQueries({ queryKey: factoryKeys.identities(projectId) }),
      ]);
    },
  });
  if (!history.data?.kept) return null;
  return (
    <RoleHistory
      revisions={history.data.items.filter((item) => item.identity_id === identityId)}
      canRestore={canRestore}
      restoring={restore.isPending}
      blocked={blocked}
      error={restore.isError ? restore.error : null}
      onRestore={(revision) => restore.mutate(revision)}
    />
  );
}
