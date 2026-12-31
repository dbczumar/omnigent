#!/usr/bin/env bash
# Run a command from the repo's .venv in a scrubbed environment, so no
# credentials or host settings from the calling shell leak into tests.
# Usage: tools/run.sh pytest tests/server/test_x.py -q
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
exec env -i \
  HOME="$HOME" \
  PATH="$root/.venv/bin:/usr/local/bin:/usr/bin:/bin" \
  LANG=C.UTF-8 \
  TMPDIR="${TMPDIR:-/tmp}" \
  UV_CACHE_DIR="${UV_CACHE_DIR:-$root/../uv-cache}" \
  OMNIGENT_SKIP_WEB_UI=true \
  "$@"
