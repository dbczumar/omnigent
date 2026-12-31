#!/usr/bin/env bash
# Run the self-serve real-server, real-browser E2E suite in a scrubbed environment.
#
#   scripts/run_real_e2e.sh                               # deterministic mock-LLM mode
#   printf '%s' "$KEY" | scripts/run_real_e2e.sh --live \
#       --profile P --model M --harness claude|codex      # real harness, key on stdin
#
# Extra arguments after the script's own flags go to pytest unchanged.
# Environment forwarded into the run: UV_DEFAULT_INDEX (sync only),
# OMNIGENT_E2E_LLM_BASE_URL (live), PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH, OMNIGENT_CI_PIPELINE.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LIVE=0
PROFILE=""
MODEL=""
HARNESS="claude"
PYTEST_ARGS=()

usage() {
  sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --live) LIVE=1 ;;
    --profile) PROFILE="${2:?--profile needs a value}"; shift ;;
    --model) MODEL="${2:?--model needs a value}"; shift ;;
    --harness) HARNESS="${2:?--harness needs claude or codex}"; shift ;;
    -h|--help) usage; exit 0 ;;
    --) shift; PYTEST_ARGS+=("$@"); break ;;
    *) PYTEST_ARGS+=("$1") ;;
  esac
  shift
done

case "$HARNESS" in
  claude|codex) ;;
  *) echo "run_real_e2e: --harness must be claude or codex" >&2; exit 2 ;;
esac

RUN_HOME="$(mktemp -d)"
RUN_TMP="$(mktemp -d)"
LOCK_BACKUP="$RUN_TMP/uv.lock.orig"
cp "$ROOT/uv.lock" "$LOCK_BACKUP"

restore_lock() {
  # Sync against an internal index can rewrite uv.lock; put back the committed bytes.
  if ! cmp -s "$LOCK_BACKUP" "$ROOT/uv.lock"; then
    cp "$LOCK_BACKUP" "$ROOT/uv.lock"
  fi
}
cleanup() {
  restore_lock
  rm -rf "$RUN_HOME" "$RUN_TMP"
}
trap cleanup EXIT

# Scrubbed environment: nothing from the caller's shell reaches the run except the
# names listed here. Fresh HOME and TMPDIR keep the run's state out of the caller's home.
scrubbed() {
  local -a forwarded=()
  local name
  for name in OMNIGENT_E2E_LLM_BASE_URL PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH OMNIGENT_CI_PIPELINE; do
    if [[ -n "${!name:-}" ]]; then
      forwarded+=("$name=${!name}")
    fi
  done
  env -i PATH="$PATH" LANG="${LANG:-C.UTF-8}" HOME="$RUN_HOME" TMPDIR="$RUN_TMP" \
    ${forwarded[@]+"${forwarded[@]}"} "$@"
}

sync_env=(OMNIGENT_SKIP_WEB_UI=true)
if [[ -n "${UV_DEFAULT_INDEX:-}" ]]; then
  sync_env+=("UV_DEFAULT_INDEX=$UV_DEFAULT_INDEX")
fi

cd "$ROOT"
scrubbed "${sync_env[@]}" uv sync --extra all --group test --group lint

pytest_cmd=("$ROOT/.venv/bin/python" -m pytest tests/e2e/omni_v2 -v --harness "$HARNESS")
if [[ -n "$PROFILE" ]]; then
  pytest_cmd+=(--profile "$PROFILE")
fi
if [[ -n "$MODEL" ]]; then
  pytest_cmd+=(--model "$MODEL")
fi
if [[ "$LIVE" -eq 1 ]]; then
  # The key arrives on this script's stdin and is inherited by pytest; it never enters argv or env.
  pytest_cmd+=(--llm-api-key-stdin)
else
  pytest_cmd+=(-m "not live")
fi

# Pytest's own arguments come last so they can override anything above.
scrubbed "${pytest_cmd[@]}" ${PYTEST_ARGS[@]+"${PYTEST_ARGS[@]}"}
