import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  factoryKeys,
  REPO_ATTRIBUTION_MAX_REPOS,
  updateRepoAttribution,
  writeErrorMessage,
  type FactoryRepoPolicy,
} from "@/lib/factoryApi";

/** One repo row as typed: lists are one entry per line. */
interface RepoDraft {
  key: number;
  repo: string;
  public: boolean;
  signoff: string;
  allowed: string;
  forbidden: string;
}

const lines = (text: string) =>
  text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);

function toDraft(policy: FactoryRepoPolicy, key: number): RepoDraft {
  return {
    key,
    repo: policy.repo,
    public: policy.public,
    signoff: policy.signoff ?? "",
    allowed: policy.allowed_trailers.join("\n"),
    forbidden: policy.forbidden_text.join("\n"),
  };
}

function toPolicy(draft: RepoDraft): FactoryRepoPolicy {
  return {
    repo: draft.repo.trim(),
    public: draft.public,
    signoff: draft.signoff.trim() || null,
    allowed_trailers: lines(draft.allowed),
    forbidden_text: lines(draft.forbidden),
  };
}

const sameRepos = (left: FactoryRepoPolicy[], right: FactoryRepoPolicy[]) =>
  JSON.stringify(left) === JSON.stringify(right);

/**
 * The owner's commit and PR attribution per repo. Save replaces the whole list. A saved list
 * that changes elsewhere replaces an unedited draft; an edited draft stays, with a notice.
 */
export function FactoryRepoAttributionField({
  projectId,
  repos,
  storedError,
}: {
  projectId: string;
  repos: FactoryRepoPolicy[];
  storedError?: string;
}) {
  const queryClient = useQueryClient();
  const [known, setKnown] = useState(repos);
  const [nextKey, setNextKey] = useState(repos.length);
  const [drafts, setDrafts] = useState(() => repos.map(toDraft));
  const [notice, setNotice] = useState<string | null>(null);
  const draftRepos = drafts.map(toPolicy);
  if (!sameRepos(repos, known)) {
    setKnown(repos);
    if (sameRepos(draftRepos, known)) {
      setDrafts(repos.map((policy, index) => toDraft(policy, nextKey + index)));
      setNextKey(nextKey + repos.length);
    } else if (!sameRepos(draftRepos, repos)) {
      setNotice("The saved policy changed elsewhere. Saving replaces it with this one.");
    }
  }
  const unsaved = !sameRepos(draftRepos, repos);
  const save = useMutation({
    mutationFn: () => updateRepoAttribution(projectId, draftRepos),
    onSuccess: (next) => {
      queryClient.setQueryData(factoryKeys.settings(projectId), next);
      // A read that was already in flight could otherwise overwrite the saved policy.
      void queryClient.invalidateQueries({ queryKey: factoryKeys.settings(projectId) });
      setNotice(null);
    },
  });
  const edit = (key: number, change: Partial<RepoDraft>) => {
    setDrafts((current) =>
      current.map((draft) => (draft.key === key ? { ...draft, ...change } : draft)),
    );
    if (save.isError) save.reset();
  };
  const add = () => {
    setDrafts((current) => [
      ...current,
      { key: nextKey, repo: "", public: true, signoff: "", allowed: "", forbidden: "" },
    ]);
    setNextKey(nextKey + 1);
    if (save.isError) save.reset();
  };
  const remove = (key: number) => {
    setDrafts((current) => current.filter((draft) => draft.key !== key));
    if (save.isError) save.reset();
  };
  return (
    <div className="flex flex-col gap-3 text-sm">
      <p className="text-muted-foreground">
        Agents follow this for every commit and pull request without asking. On a public repo, a
        commit must carry the sign-off, and no other credit line may appear unless it's listed. If
        an agent's tools add a forbidden line, or a public repo has no sign-off, the agent says so
        once and holds instead of pushing. It isn't enforced beyond that.
      </p>
      {storedError && (
        <p role="alert" className="text-destructive">
          {storedError}
        </p>
      )}
      {drafts.length === 0 && <p>No repos listed.</p>}
      <ul aria-label="Repo attribution" className="flex flex-col gap-3">
        {drafts.map((draft, index) => {
          const name = draft.repo.trim() || `repo ${index + 1}`;
          return (
            <li
              key={draft.key}
              className="flex flex-col gap-2 rounded-lg border border-border/60 p-3"
            >
              <label className="flex flex-col gap-1">
                <span>Repo</span>
                <Input
                  aria-label={`Repo ${index + 1}`}
                  placeholder="owner/name"
                  value={draft.repo}
                  disabled={save.isPending}
                  onChange={(event) => edit(draft.key, { repo: event.target.value })}
                />
              </label>
              <label className="flex items-center gap-2">
                <Checkbox
                  aria-label={`${name} is public`}
                  checked={draft.public}
                  disabled={save.isPending}
                  onCheckedChange={(checked) => edit(draft.key, { public: checked === true })}
                />
                <span>Public repo</span>
              </label>
              <label className="flex flex-col gap-1">
                <span>Sign-off</span>
                <Input
                  aria-label={`${name} sign-off`}
                  placeholder="Name <email>"
                  value={draft.signoff}
                  disabled={save.isPending}
                  onChange={(event) => edit(draft.key, { signoff: event.target.value })}
                />
              </label>
              <label className="flex flex-col gap-1">
                <span>Other allowed trailers, one per line</span>
                <Textarea
                  aria-label={`${name} allowed trailers`}
                  placeholder="Reviewed-by: Name <email>"
                  rows={2}
                  value={draft.allowed}
                  disabled={save.isPending}
                  onChange={(event) => edit(draft.key, { allowed: event.target.value })}
                />
              </label>
              <label className="flex flex-col gap-1">
                <span>Forbidden text, one per line</span>
                <Textarea
                  aria-label={`${name} forbidden text`}
                  rows={2}
                  value={draft.forbidden}
                  disabled={save.isPending}
                  onChange={(event) => edit(draft.key, { forbidden: event.target.value })}
                />
              </label>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="self-start"
                disabled={save.isPending}
                onClick={() => remove(draft.key)}
              >
                Remove {name}
              </Button>
            </li>
          );
        })}
      </ul>
      {notice && unsaved && <p role="status">{notice}</p>}
      {storedError && drafts.length === 0 && (
        <p role="status">Saving with no repos listed clears the policy.</p>
      )}
      {unsaved && !save.isError && <p role="status">Not saved yet.</p>}
      {save.isError && (
        <p role="alert" className="text-destructive">
          Not saved: {writeErrorMessage(save.error)}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={save.isPending || drafts.length >= REPO_ATTRIBUTION_MAX_REPOS}
          onClick={add}
        >
          Add a repo
        </Button>
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={(!unsaved && !storedError) || save.isPending}
          onClick={() => save.mutate()}
        >
          Save attribution
        </Button>
      </div>
    </div>
  );
}
