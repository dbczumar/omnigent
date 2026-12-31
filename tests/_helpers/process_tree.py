"""Start and stop test-owned process trees without leaking grandchildren.

Omnigent servers and runners spawn their own children (Codex app-servers,
model probes, ``databricks auth login``). Signalling only the leader pid
leaves those children running after the test. On a host with a child
subreaper they are re-parented and never exit.

Two layers handle this:

* :func:`spawn_in_new_session` makes the leader its own session and process
  group, so :func:`stop_process_tree` can signal the whole tree with ``killpg``.
  It also stamps the child with a per-spawn marker in its environment.
* :func:`kill_processes_under` is a backstop for descendants that left the
  group (``setsid``). It matches only this user's processes that carry a
  marker the caller passes in, or a ``HOME`` under a directory the test
  created. It never matches by process name, and it never matches the
  ambient ``OMNIGENT_DATA_DIR`` that pytest exports to every child.
"""

from __future__ import annotations

import contextlib
import os
import pwd
import signal
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

# Set on every process started by spawn_in_new_session. Descendants inherit it,
# so a leaked grandchild still carries it. Playwright and Chromium never do.
MARKER_ENV = "OMNIGENT_E2E_PROCESS_TREE"
_POLL_S = 0.05
_KILL_WAIT_S = 5.0


def new_process_marker() -> str:
    """Return a fresh marker for one test-owned process tree."""
    return uuid.uuid4().hex


def spawn_in_new_session(
    argv: Sequence[str], *, marker: str | None = None, **popen_kwargs: Any
) -> subprocess.Popen[bytes]:
    """Start *argv* as the leader of a new session and process group.

    The child's environment gets :data:`MARKER_ENV` set to *marker*. Pass the
    same marker to every spawn of one fixture so a single sweep covers them.

    :param argv: Command and arguments to run.
    :param marker: Marker to stamp; a fresh one when omitted.
    :param popen_kwargs: Forwarded to :class:`subprocess.Popen`. ``env``
        defaults to the current environment.
    :returns: The running process; its pid is also its process group id.
    """
    base = popen_kwargs.pop("env", None)
    popen_kwargs["env"] = {
        **(os.environ if base is None else base),
        MARKER_ENV: marker or new_process_marker(),
    }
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


def _own_group_leader(proc: subprocess.Popen[bytes]) -> bool:
    """Whether the live *proc* leads a process group of its own.

    A ``Popen`` without ``start_new_session`` shares pytest's group. Killing
    that group would kill pytest, so such processes get leader-only signals.
    """
    try:
        return os.getpgid(proc.pid) == proc.pid
    except ProcessLookupError:
        return False


def _group_has_members(pgid: int, *, include_zombies: bool) -> bool:
    """Whether any process is in group *pgid*.

    Zombies are excluded when waiting for a stop, since they hold nothing. They
    are included when checking reuse: a zombie still keeps its pid, and so its
    pgid, from being reused.
    """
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
        if stat is None or stat[2] != pgid:
            continue
        if include_zombies or stat[0] != "Z":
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
    behind as a zombie of this process.

    :param proc: A process from :func:`spawn_in_new_session`. Anything else is
        handled by signalling only the leader.
    :param timeout: Seconds to wait after SIGTERM before SIGKILL.
    """
    pgid = proc.pid
    proc.poll()  # Reap the leader if it has exited.
    if proc.returncode is None:
        grouped = _own_group_leader(proc)
    else:
        # The leader is reaped, so its pid can be reused once nothing keeps the
        # group id. Signal the group only while a member, zombie or not, names it.
        grouped = _group_has_members(pgid, include_zombies=True)

    def members_alive() -> bool:
        proc.poll()
        if grouped:
            return _group_has_members(pgid, include_zombies=False)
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


def _matches(pid: int, roots: list[str], markers: frozenset[str]) -> bool:
    """Whether *pid* is this user's and carries one of *markers* or a HOME under *roots*."""
    try:
        if os.stat(f"/proc/{pid}").st_uid != os.getuid():
            return False
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return False
    for entry in raw.split(b"\0"):
        key, sep, value = entry.partition(b"=")
        if not sep or not value:
            continue
        text = value.decode("utf-8", "surrogateescape")
        if key == MARKER_ENV.encode() and text in markers:
            return True
        if key == b"HOME" and roots and any(_is_within(os.path.normpath(text), r) for r in roots):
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
    roots: Iterable[str | os.PathLike[str]] = (),
    *,
    markers: Iterable[str] = (),
    timeout: float = _KILL_WAIT_S,
) -> list[int]:
    """Kill this user's live processes that carry one of *markers* or a HOME under *roots*.

    Matches on two things only: the :data:`MARKER_ENV` value, when it is one
    of *markers* (the markers this test issued), and the exec-time ``HOME``,
    when it equals or sits under one of *roots* (directories the test created).
    Other variables do not match. ``OMNIGENT_DATA_DIR`` is exported to every
    child of the pytest worker, Playwright and Chromium included, so it is not
    evidence of ownership. This process and its ancestors are skipped. SIGTERM
    goes first, then SIGKILL for survivors after *timeout*.

    :param roots: Temp HOME directories the test created.
    :param markers: Markers returned by :func:`new_process_marker` for this test.
    :param timeout: Seconds to wait after SIGTERM before SIGKILL.
    :returns: The pids that were signalled.
    :raises ValueError: If a root is empty or unsafe (see :func:`_normalized_root`).
    """
    normalized = [_normalized_root(root) for root in roots]
    marker_set = frozenset(m for m in markers if m)
    if (not normalized and not marker_set) or not os.path.isdir("/proc"):
        return []
    skip = _self_and_ancestors()
    targets = [
        pid
        for pid in _proc_pids()
        if pid not in skip and _pid_alive(pid) and _matches(pid, normalized, marker_set)
    ]
    for pid in targets:
        _send(pid, signal.SIGTERM)
    if not _wait_until(lambda: not any(_pid_alive(pid) for pid in targets), timeout):
        for pid in targets:
            if _pid_alive(pid):
                _send(pid, signal.SIGKILL)
        _wait_until(lambda: not any(_pid_alive(pid) for pid in targets), _KILL_WAIT_S)
    return targets
