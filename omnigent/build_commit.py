"""The git commit this process's omnigent code was built from, when it can be known."""

from __future__ import annotations

import functools
import re

_FULL_COMMIT_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def normalize_build_commit(value: object) -> str | None:
    """Return ``value`` as a full lowercase commit id, or ``None`` when it isn't one.

    :param value: A reported commit, e.g. ``"06936ea958c2c6460cc7432c5f1cd898370ab7d1"``.
    :returns: The commit id, or ``None`` for anything that isn't a full SHA-1 or SHA-256.
    """
    if not isinstance(value, str):
        return None
    commit = value.strip().lower()
    return commit if _FULL_COMMIT_RE.fullmatch(commit) else None


@functools.cache
def running_build_commit() -> str | None:
    """Return the commit this process runs, e.g. ``"06936ea9…"``, or ``None`` when unknown.

    A dev clone reports its checked-out HEAD; an install reports the commit its
    metadata records (a git install's pinned commit, or the one baked in at wheel
    build time). Cached because the code a process runs doesn't change under it,
    even when the clone's HEAD later moves, so the server reads it at startup.
    """
    from omnigent import update_check

    repo_root = update_check._find_repo_root()
    if repo_root is not None:
        return normalize_build_commit(update_check._get_head_sha(repo_root))
    info = update_check._read_installed_wheel_info()
    if info is not None and info.commit_sha:
        return normalize_build_commit(info.commit_sha)
    build_info = update_check._read_build_info()
    return normalize_build_commit(build_info[1]) if build_info is not None else None
