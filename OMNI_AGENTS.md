# The `omni-agents` branch

This branch of the fork holds an experimental prototype of Omni Agents:
long-lived agents that own tasks and get them done through Factories. It is
built on top of `omnigent-ai/omnigent` `main` and is not an upstream release.

## Working on it

- Clone the fork and add upstream for reference:

  ```sh
  git clone https://github.com/dbczumar/omnigent
  cd omnigent
  git remote add upstream https://github.com/omnigent-ai/omnigent
  ```

- Branch from the latest `origin/omni-agents`.
- Open pull requests against `omni-agents` on this fork. Never target the fork's
  `main` or `omnigent-ai/omnigent`.
- Keep pull requests small, one change each.
- Prototype features ship without feature flags.

## CI

Pull requests into `omni-agents` merge after their own local tests and one
review pass; GitHub CI does not run on them. CI, Lint, E2E Tests, E2E UI Tests,
Integration Tests, web Tests and UI Snapshot run on every push to
`omni-agents` instead. A running push run is never cancelled; each workflow
keeps at most one pending run, for the newest merge, so a busy branch still
finishes a run on a recent head. Failures are fixed after merge in small
follow-up pull requests.

## Upstream sync

`.github/workflows/sync-omni-agents.yml` merges upstream `main` into this branch
every six hours and on demand (Actions → "Sync omni-agents with upstream main" →
Run workflow). It only ever merges and fast-forward pushes; it never rebases or
force-pushes, so open pull requests stay valid.

When a sync fails, the workflow opens (or comments on) one issue titled
"omni-agents: upstream main sync failed" with the run link, and closes it on the
next successful sync. To resolve a conflict:

```sh
git fetch origin omni-agents
git fetch upstream main
git checkout -b sync/upstream-$(date +%Y%m%d) origin/omni-agents
git merge --no-ff --signoff upstream/main   # resolve conflicts, then commit
git push origin HEAD
```

Open a pull request from that branch into `omni-agents` and merge it with
"Create a merge commit". Squash or rebase would drop the upstream parent and the
next sync would conflict again.

The sync keeps this branch's CI triggers. When upstream changes a conflicting
part of one of the CI workflows listed in `CI_KEEPER_WORKFLOWS`, the sync keeps
this branch's side of each conflicting hunk and takes upstream's other edits, and
it refuses to push a merge that drops a workflow's `omni-agents` push trigger.
Conflicts in any other file still fail the sync as above.

Upstream and this branch both add database migrations, so a clean merge can
still leave two Alembic heads. The sync refuses to push one. Merge upstream by
hand, add an empty merge revision whose `down_revision` lists both heads (like
`5175b41f2261`), and check that `alembic heads` shows one.

If the failure says the push was rejected for changes under
`.github/workflows/`, the `OMNI_AGENTS_SYNC_TOKEN` secret is not set; if the
checkout step fails with an authentication error, the secret has expired.
The same manual merge above works around either until the secret is fixed.
