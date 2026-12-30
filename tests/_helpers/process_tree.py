"""Start and stop test-owned process trees without leaking grandchildren.

Omnigent servers and runners spawn their own children (Codex app-servers,
model probes, ``databricks auth login``). Signalling only the leader pid
leaves those children running after the test. On a host with a child
subreaper they are re-parented and never exit.

Two layers handle this:

* :func:`spawn_in_new_session` makes the leader its own session and process
  group, so :func:`stop_process_tree` can signal the whole tree with ``killpg``.
* :func:`kill_processes_under` is a backstop for children that left the group
  (``setsid``) or were never grouped. It matches by the test's own temp
  directory in each process's environment, never by process name.
"""

from __future__ import annotations

import contextlib
import os
import pwd
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

# Variables the product derives its home and data paths from. A process that
# still carries one of them under a test-owned directory belongs to that test.
_OWNERSHIP_ENV_KEYS = frozenset({"HOME", "OMNIGENT_DATA_DIR", "OMNIGENT_CONFIG_HOME"})
_POLL_S = 0.05
_KILL_WAIT_S = 5.0


def spawn_in_new_session(argv: Sequence[str], **popen_kwargs: Any) -> subprocess.Popen[bytes]:
    """Start *argv* as the leader of a new session and process group.

    :param argv: Command and arguments to run.
    :param popen_kwargs: Forwarded to :class:`subprocess.Popen`.
    :returns: The running process; its pid is also its process group id.
    """
    popen_kwargs["start_new_session"] = True
    return subprocess.Popen(list(argv), **popen_kwargs)


def _proc_stat(pid: int) -> tuple[str, int, int] | None:
    """Return ``(state, ppid, pgrp)`` from ``/proc/<pid>/stat``, or ``None`` if gone."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    # The comm field can hold spaces and parentheses; fields resume after the last ")".
    fields = raw.rsplit(")", 1)[1].split()
    return fields[0], int(fields[1]), int(fields[2])


def _proc_pids() -> list[int]:
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    return [int(entry) for entry in entries if entry.isdigit()]


def _pid_alive(pid: int) -> bool:
    """Whether *pid* still runs. A zombie has exited, so it counts as gone."""
    stat = _proc_stat(pid)
    return stat is not None and stat[0] != "Z"


def _leads_group(proc: subprocess.Popen[bytes]) -> bool:
    """Whether *proc* leads a process group of its own.

    A ``Popen`` without ``start_new_session`` shares pytest's group. Killing
    that group would kill pytest, so such processes get leader-only signals.
    A reaped process's pid can only name a group it led, so that case counts
    as grouped.
    """
    if proc.poll() is not None:
        return True
    try:
        return os.getpgid(proc.pid) == proc.pid
    except ProcessLookupError:
        return False


def _group_alive(pgid: int) -> bool:
    """Whether any non-zombie process is still in group *pgid*."""
    if not os.path.isdir("/proc"):
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    for pid in _proc_pids():
        stat = _proc_stat(pid)
        if stat is not None and stat[2] == pgid and stat[0] != "Z":
            return True
    return False


def _send(pid: int, sig: int) -> None:
    """Signal *pid*, ignoring processes that already exited or belong to another user."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, sig)


def _wait_until(predicate: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(_POLL_S)
    return bool(predicate())


def stop_process_tree(proc: subprocess.Popen[bytes], timeout: float = 10.0) -> None:
    """Terminate *proc* and every process still in its process group.

    SIGTERM goes to the whole group. Anything still in the group after
    *timeout* seconds gets SIGKILL. The leader is reaped, so it is not left
    behind as a zombie of this process. A process that already exited and
    has no group members left is a no-op.

    :param proc: A process from :func:`spawn_in_new_session`. Anything else is
        handled by signalling only the leader.
    :param timeout: Seconds to wait after SIGTERM before SIGKILL.
    """
    pgid = proc.pid
    grouped = _leads_group(proc)

    def members_alive() -> bool:
        proc.poll()  # Reap the leader if it has exited.
        if grouped:
            return _group_alive(pgid)
        return proc.returncode is None

    def signal_tree(sig: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if grouped:
                os.killpg(pgid, sig)
            else:
                proc.send_signal(sig)

    signal_tree(signal.SIGTERM)
    if _wait_until(lambda: not members_alive(), timeout):
        return
    signal_tree(signal.SIGKILL)
    _wait_until(lambda: not members_alive(), _KILL_WAIT_S)


def _normalized_root(root: str | os.PathLike[str]) -> str:
    """Return the absolute, normalized form of *root*, refusing unsafe prefixes.

    :raises ValueError: For an empty path, the filesystem root, the temp dir
        itself, or any directory that contains the real home.
    """
    text = os.fspath(root)
    if not text.strip():
        raise ValueError("process sweep root must not be empty")
    path = os.path.normpath(os.path.abspath(text))
    real_home = os.path.normpath(pwd.getpwuid(os.getuid()).pw_dir)
    temp_dir = os.path.normpath(tempfile.gettempdir())
    if path in (os.sep, temp_dir) or real_home == path or real_home.startswith(path + os.sep):
        raise ValueError(f"refusing to sweep processes under {path!r}")
    return path


def _is_within(value: str, root: str) -> bool:
    return value == root or value.startswith(root + os.sep)


def _owned_under(pid: int, roots: list[str]) -> bool:
    """Whether *pid* runs as this user with an ownership env var under *roots*."""
    try:
        if os.stat(f"/proc/{pid}").st_uid != os.getuid():
            return False
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return False
    for entry in raw.split(b"\0"):
        key, sep, value = entry.partition(b"=")
        if not sep or not value or key.decode("utf-8", "replace") not in _OWNERSHIP_ENV_KEYS:
            continue
        normalized = os.path.normpath(value.decode("utf-8", "surrogateescape"))
        if any(_is_within(normalized, root) for root in roots):
            return True
    return False


def _self_and_ancestors() -> set[int]:
    """Pids of this process and its parents, which a sweep must never signal."""
    seen: set[int] = set()
    pid = os.getpid()
    while pid > 0 and pid not in seen:
        seen.add(pid)
        stat = _proc_stat(pid)
        if stat is None:
            break
        pid = stat[1]
    return seen


def kill_processes_under(
    roots: Iterable[str | os.PathLike[str]], *, timeout: float = _KILL_WAIT_S
) -> list[int]:
    """Kill live processes whose HOME or Omnigent data/config env points under *roots*.

    Scans ``/proc`` for processes running as this user whose exec-time
    ``HOME``, ``OMNIGENT_DATA_DIR`` or ``OMNIGENT_CONFIG_HOME`` equals or sits
    under one of *roots*. Matching is on those values only, so a process
    from another test or a developer's own server is never a match. This
    process and its ancestors are skipped. SIGTERM goes first, then SIGKILL
    for survivors after *timeout*.

    :param roots: Temp directories the test created, e.g. its ``HOME``.
    :param timeout: Seconds to wait after SIGTERM before SIGKILL.
    :returns: The pids that were signalled.
    :raises ValueError: If a root is empty or unsafe (see :func:`_normalized_root`).
    """
    normalized = [_normalized_root(root) for root in roots]
    if not normalized or not os.path.isdir("/proc"):
        return []
    skip = _self_and_ancestors()
    targets = [
        pid
        for pid in _proc_pids()
        if pid not in skip and _pid_alive(pid) and _owned_under(pid, normalized)
    ]
    for pid in targets:
        _send(pid, signal.SIGTERM)
    if not _wait_until(lambda: not any(_pid_alive(pid) for pid in targets), timeout):
        for pid in targets:
            if _pid_alive(pid):
                _send(pid, signal.SIGKILL)
        _wait_until(lambda: not any(_pid_alive(pid) for pid in targets), _KILL_WAIT_S)
    return targets
