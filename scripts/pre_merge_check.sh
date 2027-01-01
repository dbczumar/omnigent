#!/usr/bin/env bash
# Local pre-merge gate for the omni-agents-v2 integration branch.
#
# Runs a fast subset of CI's lint job against your branch before you push:
#   1. reference policy (dev/lint/lint_reference_policy.py) against the base
#   2. uv.lock uses the public PyPI index (committed file, then working tree)
#   3. ruff check and ruff format --check on changed Python files
#      (or the whole tree with --all)
#   4. custom lint rules (python -m dev.lint.custom_lint)
#   5. optional pytest on the paths you pass
#
# It does NOT run the full CI parity set. CI runs `uv run pre-commit run
# --all-files` (ruff, Pyrefly, TypeScript, pnpm and ktlint hooks, and more).
# Run `.venv/bin/pre-commit run --all-files` as well before a PR is ready.
#
# Usage:
#   scripts/pre_merge_check.sh                 checks on changed Python files
#   scripts/pre_merge_check.sh --all           ruff over the whole tree
#   scripts/pre_merge_check.sh tests/scripts/test_foo.py ...
#                                              also run pytest on the given paths
#
# Environment:
#   PRE_MERGE_BASE   base ref to diff against (default: origin/omni-agents-v2)
#   UV_DEFAULT_INDEX set when installing through an internal package proxy. Then
#                    only the proxy registry URLs in the working-tree uv.lock are
#                    rewritten to public PyPI. Other edits in uv.lock are kept,
#                    and the committed lockfile is checked as-is.
#
# Setup (once): uv sync --extra all --group test --group lint
#   The custom lint rules include web checks that load web/node_modules, so
#   also run: pnpm install --frozen-lockfile --filter web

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
committed_lock="$(mktemp)"
trap 'rm -f "$committed_lock"' EXIT
git show HEAD:uv.lock > "$committed_lock"
python3 scripts/normalize_uv_lock_registry.py --check "$committed_lock"
if [ -n "${UV_DEFAULT_INDEX:-}" ]; then
  # A proxy URL from `uv sync` is not a real lock edit: rewrite only the URLs.
  python3 scripts/normalize_uv_lock_registry.py uv.lock
fi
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
  # Changed Python files: committed and uncommitted, relative to the merge base
  # with the base ref. Upstream-only changes on the base are not linted here.
  mapfile -t changed < <(git diff --merge-base "$BASE" --name-only --diff-filter=ACMR -- '*.py')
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
