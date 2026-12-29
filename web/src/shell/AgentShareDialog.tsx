// Share… for a created agent: who it's for and who owns it. Sharing gives people Editor
// access and moves nothing; Promote is a separate action that never shares.

import { type FormEvent, useId, useMemo, useState } from "react";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { UserSuggestionCombobox } from "@/components/PermissionsModal";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { RadioGroupSegment, RadioGroupSegmented } from "@/components/ui/radio-group";
import { useUserSearch } from "@/hooks/useUserSearch";
import { ApiError } from "@/lib/apiError";
import {
  factoryKeys,
  factorySharesKey,
  listFactoryShares,
  shareFactoryProject,
  writeErrorMessage,
} from "@/lib/factoryApi";
import { OMNI_AGENTS_QUERY_KEY, type OmniAgent } from "@/lib/omniAgentsApi";
import { retryTransientErrors } from "@/lib/queryRetry";
import { sharingUnsupported } from "@/projectHome/FactoryShareDialog";
import { readFactorySettings } from "@/projectHome/useFactoryProject";

/** The informational line shown while the person sharing stays the agent's owner. */
export const ACTS_AS_YOU_WARNING = "They'll be able to act as you.";

export function AgentShareDialog({ agent, onClose }: { agent: OmniAgent; onClose: () => void }) {
  const queryClient = useQueryClient();
  const fieldId = useId();
  const audienceId = useId();
  const ownerId = useId();
  const [person, setPerson] = useState("");
  const [sharedWith, setSharedWith] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const userSearch = useUserSearch(person);
  const suggestions = useMemo(() => userSearch.suggestions, [userSearch.suggestions]);
  // A Manager shares someone else's agent; only its owner stays "you".
  const ownedByViewer = agent.access === undefined || agent.access === "owner";
  // Shares live on the agent's board, which its first chat turns on.
  const board = useQuery({
    queryKey: factoryKeys.settings(agent.project_id),
    queryFn: () => readFactorySettings(agent.project_id),
    retry: retryTransientErrors,
  });
  // The deployment's sharing policy may not allow Editor; the shares list says which levels it does.
  const shares = useInfiniteQuery({
    queryKey: factorySharesKey(agent.project_id),
    queryFn: ({ pageParam }) => listFactoryShares(agent.project_id, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    enabled: board.data?.enabled === true,
    retry: retryTransientErrors,
  });
  const grantable = shares.data?.pages[0]?.grantable_levels;
  const editorNotAllowed = grantable !== undefined && !grantable.includes("editor");
  const notStarted =
    (board.isSuccess && board.data.enabled !== true) ||
    (board.error instanceof ApiError && board.error.status === 404);

  const share = useMutation({
    mutationFn: (userId: string) => shareFactoryProject(agent.project_id, userId, "editor"),
    onSuccess: (granted) => {
      setSharedWith((current) =>
        current.includes(granted.user_id) ? current : [...current, granted.user_id],
      );
      setPerson("");
      setError(null);
    },
    onError: (cause) => {
      if (cause instanceof ApiError && cause.status === 404 && !sharingUnsupported(cause)) {
        // Its board went off since the dialog read it: show why instead of "not found".
        void queryClient.invalidateQueries({ queryKey: factoryKeys.settings(agent.project_id) });
        setError(null);
        return;
      }
      setError(
        sharingUnsupported(cause)
          ? "This server can't share agents yet. Update Omnigent to share it."
          : writeErrorMessage(cause),
      );
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: factorySharesKey(agent.project_id) });
      void queryClient.invalidateQueries({ queryKey: OMNI_AGENTS_QUERY_KEY });
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    const userId = person.trim();
    if (userId && !share.isPending) share.mutate(userId);
  }

  return (
    <Dialog open onOpenChange={(next) => !next && !share.isPending && onClose()}>
      <DialogContent className="sm:max-w-md" data-testid="agent-share-dialog">
        <DialogHeader>
          <DialogTitle>Share {agent.name}</DialogTitle>
          <DialogDescription>
            People you share it with can chat with it and give it work. It stays where it is in your
            sidebar.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <span id={audienceId} className="text-sm font-medium">
              Share with
            </span>
            <RadioGroupSegmented aria-labelledby={audienceId} value="people">
              <RadioGroupSegment value="people" data-testid="agent-share-with-people">
                People
              </RadioGroupSegment>
              <RadioGroupSegment value="team" disabled data-testid="agent-share-with-team">
                A team
              </RadioGroupSegment>
            </RadioGroupSegmented>
            <span className="text-sm text-muted-foreground">
              Teams aren't set up yet, so share with people for now.
            </span>
          </div>
          <div className="flex flex-col gap-1.5">
            <label htmlFor={fieldId} className="text-sm font-medium">
              Person
            </label>
            <div className="flex items-start gap-2">
              <div className="min-w-0 flex-1">
                <UserSuggestionCombobox
                  requireSuggestionSelection
                  id={fieldId}
                  suggestions={suggestions}
                  isLoading={userSearch.isLoading}
                  isSearchSettled={userSearch.isSettled}
                  searchError={userSearch.hasError ? { retry: userSearch.retrySearch } : undefined}
                  value={person}
                  onChange={setPerson}
                  disabled={share.isPending}
                />
              </div>
              <Button
                type="submit"
                size="sm"
                loading={share.isPending}
                disabled={
                  share.isPending ||
                  board.isPending ||
                  notStarted ||
                  editorNotAllowed ||
                  person.trim() === ""
                }
                data-testid="agent-share-submit"
              >
                Share
              </Button>
            </div>
            {notStarted ? (
              <span className="text-sm text-muted-foreground" data-testid="agent-share-not-started">
                {ownedByViewer
                  ? `Open a chat with ${agent.name} first. You can share it once it has started.`
                  : `Its owner needs to open a chat with ${agent.name} before it can be shared.`}
              </span>
            ) : editorNotAllowed ? (
              <span className="text-sm text-muted-foreground" data-testid="agent-share-no-editor">
                This app doesn't allow sharing at Editor, so this agent can't be shared here.
              </span>
            ) : (
              <span className="text-sm text-muted-foreground">They get Editor access.</span>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <span id={ownerId} className="text-sm font-medium">
              Owner
            </span>
            {ownedByViewer ? (
              <>
                {/* A team's service principal can own it once teams exist. */}
                <RadioGroupSegmented aria-labelledby={ownerId} value="me">
                  <RadioGroupSegment value="me" data-testid="agent-share-owner-me">
                    You
                  </RadioGroupSegment>
                </RadioGroupSegmented>
                {/* Informs without blocking, so it isn't announced as an alert. */}
                <Alert role="note" data-testid="agent-share-acts-as-you">
                  <AlertDescription>
                    {ACTS_AS_YOU_WARNING} Its work runs with your access.
                  </AlertDescription>
                </Alert>
              </>
            ) : (
              <span className="text-sm text-muted-foreground" data-testid="agent-share-owner">
                {agent.owner ?? "Its owner"} owns it, and its work runs with their access.
              </span>
            )}
          </div>
          {error && (
            <p role="alert" data-testid="agent-share-error" className="text-sm text-destructive">
              {error}
            </p>
          )}
          {sharedWith.length > 0 && (
            <p role="status" className="text-sm" data-testid="agent-share-done">
              Shared with {sharedWith.join(", ")} as Editor.
            </p>
          )}
        </form>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={share.isPending}>
            Done
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
