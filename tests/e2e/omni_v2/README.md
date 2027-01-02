# Self-serve real-server E2E runner

Any contributor can run these tests without help from a maintainer. Each test
starts its own `omnigent server`, loads the app in headless Chromium through
Playwright, and deletes the throwaway sessions, projects, and agents it created,
even when the test fails.

## Run it

```bash
# Deterministic mode: real server and browser, mock LLM, no credentials.
scripts/run_real_e2e.sh

# Live mode: a real Claude or Codex harness on a real host, prompt sent through the browser.
printf '%s' "$MODEL_KEY" | OMNIGENT_E2E_LLM_BASE_URL="$GATEWAY_ROOT" \
  scripts/run_real_e2e.sh --live --profile "$PROFILE" --model "$MODEL" --harness claude

# Pass pytest arguments after the script's flags, for example one test:
scripts/run_real_e2e.sh -k phone
```

The runner executes in `env -i` with a fresh `HOME` and `TMPDIR`. Only
`UV_DEFAULT_INDEX` (sync only), `OMNIGENT_E2E_LLM_BASE_URL`,
`PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH`, `PLAYWRIGHT_BROWSERS_PATH` (default
`~/.cache/ms-playwright`), `UV_CACHE_DIR`, `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`,
and `OMNIGENT_CI_PIPELINE` are forwarded. If `UV_DEFAULT_INDEX` is set, the script
normalizes registry URLs in `uv.lock` back to public PyPI after the sync.

Run pytest directly with `.venv/bin/python -m pytest tests/e2e/omni_v2 -v`. Add
`-m "not live"` to skip the live test.

## Keys

- In live mode the script holds stdin on fd 3 and passes `--llm-api-key-fd 3`.
  Pytest's default fd capture redirects fd 0, so the key is read from fd 3 and
  survives capture. `--llm-api-key-stdin` reads piped stdin with `-s`, and
  `--llm-api-key` exists for parity with the rest of the suite; prefer the first.
- A relay on loopback holds the key in memory. The server and host see only a
  per-run random placeholder and the relay URL. Each relay counts the requests it
  forwards, and the live test asserts at least one went through.
- After each run, every file under the test root and the optional
  `OMNIGENT_HARNESS_TMP_PARENT` directory is scanned for the key. A match fails the run.
- `--model` sets `OMNIGENT_MODEL` on the host, where the harness reads it.
- Without a key, the live test skips. With `OMNIGENT_CI_PIPELINE=real-agent-e2e` it fails
  instead.

## Browsers

- Viewports: desktop 1440x900, phone 390x844 with touch and mobile emulation.
- The phone smoke test asserts 44px minimum tap targets on visible controls.
- Chromium resolution order: `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH`, then Playwright's
  bundled Chromium, then `/usr/bin/google-chrome`, `/usr/bin/chromium`, or
  `/usr/bin/chromium-browser`.
- The web UI is built with `pnpm --filter web run build` when `pnpm` is installed.
  Set `--omni-v2-skip-build` or `OMNIGENT_SKIP_WEB_UI=true` to skip that step. Without a
  built bundle the server serves its API landing page, and the smoke test checks that.

## Cleanup

Each run names its resources `e2e-v2-<8hex>`. Teardown deletes what the run tracked,
then sweeps every page of sessions (archived and any kind included), projects, agents,
and Omni Agents carrying that prefix. Omni Agents are purged directly, and the sweep
covers both the active and the soft-deleted Omni Agent listings. To sweep leftovers from
any server:

```bash
.venv/bin/python -m tests.e2e.omni_v2._cleanup --base-url http://127.0.0.1:8080 \
  --prefix e2e-v2-1a2b3c4d --email you@example.com
```

The command prints a JSON report and exits non-zero if any delete failed.

## Files

- `_stack.py`: `OmniV2Stack` starts the server, the mock or relay, and the host.
- `_key_relay.py`: key relay, `ModelKey`, key readers for fd and stdin, and the leak scanner.
- `_cleanup.py`: `ThrowawayRegistry` and the sweep CLI.
- `_browser.py`: Playwright sessions at both viewports and the tap-target check.
- `conftest.py`: options and the `omni_v2_stack` and `omni_v2_live_stack` fixtures.
- `test_self_serve_runner.py`: unit tests, the fd subprocess test, the desktop and phone
  smoke tests, and the live test.
