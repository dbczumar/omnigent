# Real-agent suites: running them on a real model

`tests/e2e/learning/` and `tests/e2e/journeys/` run a real Omni agent on a real server,
host and model. Without a model key every case skips, or fails in CI.

## The key route: stdin, memory only

The key goes on pytest's stdin, never on a command line, in a file or in an environment
variable:

```bash
PROFILE=<workspace profile with the model gateway>
HOST=<that profile's workspace URL>
TH=$(mktemp -d)   # throwaway HOME: a host-only profile, so no credential is copied
printf '[%s]\nhost = %s\n' "$PROFILE" "$HOST" > "$TH/.databrickscfg"

databricks auth token --profile "$PROFILE" | jq -r .access_token |
  env -i PATH="$PATH" LANG=C.UTF-8 HOME="$TH" TMPDIR="$(mktemp -d)" \
    .venv/bin/python -m pytest tests/e2e/journeys/test_<case>.py \
    --llm-api-key-stdin --profile "$PROFILE" --model databricks-claude-opus-5-5 \
    -p no:cacheprovider -q -s -rA
```

What happens to the key:

- pytest reads the first stdin line (`--llm-api-key-stdin`) and keeps it in memory.
- A loopback relay in the pytest process (`_key_relay.py`) holds it. Every process the
  stack starts (server, hosts, Claude Code) gets a placeholder key and the relay's URL;
  the relay swaps in the real key on the way to the workspace. So the host's
  `config.yaml`, Claude Code's settings and the server config only ever hold the
  placeholder.
- When each case's stack shuts down, it scans every file under the case's directory for
  the key and fails the case if it finds one. The log line
  `[real-agent] key scan: no copy in <dir>` is the proof.

Rules:

- Don't put the key in a shell variable, `--llm-api-key`, a file, a log, a ticket or a
  message. Pipe it straight from `databricks auth token` into pytest.
- Start pytest from `env -i` with only the variables above, and a fresh HOME and TMPDIR.
  Delete both when the run ends.
- The token lasts about an hour. Run one test file per pipe so a long run doesn't
  outlive it.

`--llm-api-key` still works (CI passes its secret that way), and goes through the same
relay, so nothing the stack writes holds the key either way.

## Base-revision runs

To show a case fails before a fix, check out the base commit in a worktree, copy in this
branch's `tests/` tree, and run the same command there with `PYTHONPATH=<worktree>`, so
the server, hosts and runners import the base source. Or set
`OMNIGENT_COMPAT_SERVER_PYTHON` and `OMNIGENT_COMPAT_RUNNER_PYTHON` to a venv built from
the base revision.
