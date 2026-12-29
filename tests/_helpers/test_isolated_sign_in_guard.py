"""An isolated test runtime must never start an interactive Databricks login."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from omnigent.inner.codex_executor import (
    ISOLATED_RUNTIME_BEARER_COMMAND,
    ISOLATED_RUNTIME_SIGN_IN_MESSAGE,
)
from tests._helpers.live_server import isolated_process_env

_UNITY_GATEWAY_HELPER = shutil.which("ug")


def _login_processes_under(home: Path) -> list[int]:
    """Return pids of ``auth login`` processes whose HOME is *home*."""
    pids = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
            environ = (entry / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"auth" in argv and b"login" in argv and f"HOME={home}".encode() in environ:
            pids.append(int(entry.name))
    return pids


def test_isolated_env_replaces_sign_in_with_a_failing_command(tmp_path: Path) -> None:
    env = isolated_process_env(tmp_path, {}, {"PATH": os.environ["PATH"]})

    assert env["DATABRICKS_BEARER_COMMAND"] == ISOLATED_RUNTIME_BEARER_COMMAND
    result = subprocess.run(
        shlex.split(env["DATABRICKS_BEARER_COMMAND"]),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr.strip() == ISOLATED_RUNTIME_SIGN_IN_MESSAGE


def test_isolated_env_keeps_an_explicit_bearer_command(tmp_path: Path) -> None:
    env = isolated_process_env(tmp_path, {"DATABRICKS_BEARER_COMMAND": "broker"}, {})

    assert env["DATABRICKS_BEARER_COMMAND"] == "broker"


@pytest.mark.parametrize("name", ["DATABRICKS_BEARER", "DATABRICKS_CONFIG_PROFILE"])
def test_isolated_env_leaves_a_tests_own_sign_in_alone(tmp_path: Path, name: str) -> None:
    env = isolated_process_env(tmp_path, {name: "value"}, {})

    assert "DATABRICKS_BEARER_COMMAND" not in env


def test_isolated_env_leaves_a_seeded_profile_alone(tmp_path: Path) -> None:
    (tmp_path / ".databrickscfg").write_text("[DEFAULT]\n")

    env = isolated_process_env(tmp_path, {}, {})

    assert "DATABRICKS_BEARER_COMMAND" not in env


@pytest.mark.skipif(
    _UNITY_GATEWAY_HELPER is None or not Path("/proc").is_dir(),
    reason="needs the Unity Gateway helper and /proc",
)
def test_browser_login_helper_fails_fast_without_a_login(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    env = isolated_process_env(home, {}, {"PATH": "/usr/local/bin:/usr/bin:/bin"})
    started = time.monotonic()

    # The same argv the machine-managed Codex provider runs for a token.
    result = subprocess.run(
        [
            _UNITY_GATEWAY_HELPER,
            "auth-token",
            "--host",
            "https://example.invalid",
            "--browser-login",
        ],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert time.monotonic() - started < 30
    assert result.returncode != 0
    assert result.stdout == ""
    assert ISOLATED_RUNTIME_SIGN_IN_MESSAGE in result.stderr
    assert len(result.stderr.strip().splitlines()) == 1
    assert _login_processes_under(home) == []
