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

If the failure says the push was rejected for changes under
`.github/workflows/`, the `OMNI_AGENTS_SYNC_TOKEN` secret is not set; if the
checkout step fails with an authentication error, the secret has expired.
The same manual merge above works around either until the secret is fixed.
