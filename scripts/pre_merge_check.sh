#!/usr/bin/env bash
# One-command pre-merge gate for the omni-agents-v2 integration branch.
#
# Runs the same checks CI's lint job runs, so a contributor can clear them
# locally before opening a PR. Works in a scrubbed environment (env -i) and
# needs no credentials.
#
# Usage:
#   scripts/pre_merge_check.sh                 lint checks on changed Python files
#   scripts/pre_merge_check.sh --all           ruff over the whole tree
#   scripts/pre_merge_check.sh tests/scripts/test_foo.py ...
#                                              also run pytest on the given paths
#
# Environment:
#   PRE_MERGE_BASE   base ref to diff against (default: origin/omni-agents-v2)
#   UV_DEFAULT_INDEX set when installing through an internal package proxy. The
#                    script restores uv.lock on exit, so a proxy URL written by
#                    `uv sync` never reaches a commit.
#
# Setup (once): uv sync --extra all --group test --group lint

set -euo pipefail

: "${PATH:=/usr/local/bin:/usr/bin:/bin}"
export PATH

BASE="${PRE_MERGE_BASE:-origin/omni-agents-v2}"
ALL=0
PYTEST_ARGS=()
for arg in "$@"; do
  case "$arg" in
    --all) ALL=1 ;;
    *) PYTEST_ARGS+=("$arg") ;;
  esac
done

repo_root="$(git rev-parse --show-toplevel)"
cd "$repo_root"

if [ -n "${UV_DEFAULT_INDEX:-}" ]; then
  trap 'git checkout -- uv.lock 2>/dev/null || true' EXIT
fi

if ! git rev-parse --verify -q "${BASE}^{commit}" >/dev/null; then
  echo "error: base ref '$BASE' is not available. Fetch it with: git fetch origin omni-agents-v2" >&2
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "error: .venv is missing. Set it up with: uv sync --extra all --group test --group lint" >&2
  exit 1
fi

step() {
  printf '\n==> %s\n' "$1"
}

step "Reference policy (base $BASE, head HEAD)"
python3 dev/lint/lint_reference_policy.py --base "$BASE" --head HEAD

step "uv.lock uses the public PyPI index"
python3 scripts/normalize_uv_lock_registry.py --check uv.lock

step "Ruff"
if [ -x .venv/bin/ruff ]; then
  ruff=.venv/bin/ruff
else
  ruff=ruff
fi
if [ "$ALL" -eq 1 ]; then
  "$ruff" check .
  "$ruff" format --check .
else
  # Changed Python files: committed and uncommitted, relative to the base.
  mapfile -t changed < <(git diff --name-only --diff-filter=ACMR "$BASE" -- '*.py')
  if [ "${#changed[@]}" -eq 0 ]; then
    echo "no changed Python files"
  else
    "$ruff" check "${changed[@]}"
    "$ruff" format --check "${changed[@]}"
  fi
fi

step "Custom lint rules"
.venv/bin/python -m dev.lint.custom_lint

if [ "${#PYTEST_ARGS[@]}" -gt 0 ]; then
  step "pytest ${PYTEST_ARGS[*]}"
  .venv/bin/python -m pytest "${PYTEST_ARGS[@]}"
fi

step "Pre-merge checks passed"
