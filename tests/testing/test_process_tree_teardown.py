"""Unit tests for the process-tree teardown helpers.

Each test builds real Python processes, so group signalling and the ``/proc``
sweep run against live pids. No server, runner or browser is involved.
"""

from __future__ import annotations

import os
import pwd
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests._helpers.process_tree import (
    kill_processes_under,
    new_process_marker,
    spawn_in_new_session,
    stop_process_tree,
)

pytestmark = pytest.mark.skipif(
    not Path("/proc/self").is_dir(), reason="process-tree sweep reads /proc"
)

# One script plays every role so the chain is a single file. Each non-top role
# writes its pid only after its setup, so the test knows the process exists
# and is armed before it stops anything. The grandchild ignores SIGTERM,
# which forces the group stop down its SIGKILL path.
_CHAIN_SCRIPT = r"""
import os, signal, subprocess, sys, time
from pathlib import Path

role, pid_dir, home, escape = sys.argv[1], Path(sys.argv[2]), sys.argv[3], sys.argv[4] == "1"


def record(name):
    tmp = pid_dir / (name + ".tmp")
    tmp.write_text(str(os.getpid()))
    os.replace(tmp, pid_dir / (name + ".pid"))


def spawn(next_role):
    # The child inherits the parent's group unless the leaf calls setsid().
    argv = [sys.executable, __file__, next_role, str(pid_dir), home, sys.argv[4]]
    subprocess.Popen(argv, env={**os.environ, "HOME": home})


if role == "top":
    spawn("mid")
elif role == "mid":
    spawn("leaf")
    record("mid")
else:
    if escape:
        os.setsid()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    record("leaf")
time.sleep(600)
"""

_SLEEPER = [sys.executable, "-c", "import time; time.sleep(600)"]


def _wait_for_pid(pid_dir: Path, name: str, timeout: float = 15.0) -> int:
    path = pid_dir / f"{name}.pid"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return int(path.read_text())
        time.sleep(0.05)
    raise AssertionError(f"{name} never reported its pid")


def _gone(pid: int) -> bool:
    """Whether *pid* is absent or a zombie, which has exited and holds nothing."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return True
    return raw.rsplit(")", 1)[1].split()[0] == "Z"


def _start_chain(
    tmp_path: Path, *, escape: bool, marker: str
) -> tuple[subprocess.Popen[bytes], Path, Path]:
    """Start top -> mid -> leaf and wait until the leaf is armed.

    :returns: ``(top, pid_dir, home)``. ``home`` is the HOME the chain carries.
    """
    script = tmp_path / "chain.py"
    script.write_text(_CHAIN_SCRIPT)
    pid_dir = tmp_path / "pids"
    pid_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    top = spawn_in_new_session(
        [sys.executable, str(script), "top", str(pid_dir), str(home), "1" if escape else "0"],
        marker=marker,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    _wait_for_pid(pid_dir, "leaf")
    return top, pid_dir, home


def test_stop_process_tree_kills_grandchild_that_ignores_sigterm(tmp_path: Path) -> None:
    marker = new_process_marker()
    top, pid_dir, _home = _start_chain(tmp_path, escape=False, marker=marker)
    mid_pid = _wait_for_pid(pid_dir, "mid")
    leaf_pid = _wait_for_pid(pid_dir, "leaf")
    try:
        assert not _gone(leaf_pid), "precondition: grandchild should be running"
        stop_process_tree(top, timeout=1.0)

        assert top.returncode is not None, "leader was not reaped"
        assert _gone(mid_pid), f"child {mid_pid} survived the group stop"
        assert _gone(leaf_pid), f"grandchild {leaf_pid} survived the SIGKILL escalation"
    finally:
        stop_process_tree(top, timeout=1.0)
        kill_processes_under([tmp_path / "home"], markers=[marker], timeout=1.0)


@pytest.mark.parametrize("sweep_by", ["home", "marker"])
def test_sweep_kills_grandchild_that_left_the_group(tmp_path: Path, sweep_by: str) -> None:
    marker = new_process_marker()
    top, pid_dir, home = _start_chain(tmp_path, escape=True, marker=marker)
    leaf_pid = _wait_for_pid(pid_dir, "leaf")
    try:
        stop_process_tree(top, timeout=1.0)
        # The leaf called setsid(), so the group stop could not reach it.
        assert not _gone(leaf_pid), "precondition: escaped grandchild should outlive the group"

        if sweep_by == "home":
            killed = kill_processes_under([home], timeout=1.0)
        else:
            killed = kill_processes_under(markers=[marker], timeout=1.0)

        assert leaf_pid in killed
        assert _gone(leaf_pid), f"escaped grandchild {leaf_pid} survived the sweep"
    finally:
        stop_process_tree(top, timeout=1.0)
        kill_processes_under([home], markers=[marker], timeout=1.0)


def test_sweep_ignores_ambient_data_dir_and_other_markers(tmp_path: Path) -> None:
    # OMNIGENT_DATA_DIR is exported to every child of the pytest worker, so a
    # process carrying it is not ours and must survive a sweep over that dir.
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    ambient = subprocess.Popen(_SLEEPER, env={**os.environ, "OMNIGENT_DATA_DIR": str(data_dir)})
    # A process we started, but under a different marker than the sweep names.
    ours = spawn_in_new_session(_SLEEPER, marker=new_process_marker())
    try:
        killed = kill_processes_under([tmp_path], markers=[new_process_marker()], timeout=1.0)

        assert ambient.pid not in killed
        assert ours.pid not in killed
        assert ambient.poll() is None, "sweep killed a process that only inherited the data dir"
        assert ours.poll() is None, "sweep killed a process under another test's marker"
    finally:
        stop_process_tree(ours, timeout=1.0)
        ambient.kill()
        ambient.wait(timeout=5)


def test_stop_process_tree_leaves_non_grouped_process_group_alone() -> None:
    # Started without start_new_session, this process shares pytest's group.
    # Signalling that group would kill pytest, and would also kill the sibling
    # below, so the sibling surviving shows only the leader was signalled.
    target = subprocess.Popen(_SLEEPER)
    sibling = subprocess.Popen(_SLEEPER)
    try:
        assert os.getpgid(target.pid) == os.getpgrp(), "precondition: target shares our group"
        stop_process_tree(target, timeout=2.0)

        assert target.returncode is not None
        assert sibling.poll() is None, "stop_process_tree signalled pytest's process group"
    finally:
        sibling.kill()
        sibling.wait(timeout=5)


_REAL_HOME = pwd.getpwuid(os.getuid()).pw_dir


@pytest.mark.parametrize("root", ["", "/", _REAL_HOME, str(Path(_REAL_HOME).parent)])
def test_sweep_refuses_unsafe_roots(root: str) -> None:
    with pytest.raises(ValueError):
        kill_processes_under([root])
