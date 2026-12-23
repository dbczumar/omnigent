"""Serve one terminal session for the iOS Simulator keyboard proof (not a CI test).

Starts the e2e live server and runner, creates a session whose shell is an
interactive bash with a command log, writes its URL, and waits until the
Simulator run signals it is done.
"""

from __future__ import annotations

import gzip
import io
import os
import tarfile
import time
from pathlib import Path

import httpx
import pytest

_HOME = Path(os.environ["HOME"])
_PROOF = Path(os.environ["PROOF_DIR"])

_AGENT_YAML = f"""\
name: key_proof
prompt: |
  You are a terminal demo assistant. Reply with one short sentence.
executor:
  model: gpt-4o-mini
  harness: openai-agents
os_env:
  type: caller_process
  cwd: .
  sandbox:
    type: none
terminals:
  bash:
    command: bash
    args: ["--rcfile", "{_HOME}/.bashrc", "-i"]
    os_env:
      type: caller_process
      cwd: .
      sandbox:
        type: none
"""


@pytest.fixture
def terminal_session(live_server: str, tmp_path_factory: pytest.TempPathFactory):
    from tests._helpers.session import bind_session_runner, post_session_bundle
    from tests.e2e_ui import conftest as e2e

    respawned = e2e._ensure_runner_online(live_server, tmp_path_factory)
    runner_id = str(e2e._server_state["runner_id"])
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz, tarfile.open(fileobj=gz, mode="w") as tar:
        data = _AGENT_YAML.encode()
        info = tarfile.TarInfo(name="key_proof.yaml")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    resp = post_session_bundle(httpx.post, f"{live_server}/v1/sessions", buf.getvalue(), timeout=120.0)
    resp.raise_for_status()
    session_id = resp.json()["session_id"]
    bind_session_runner(httpx.patch, live_server, session_id, runner_id, timeout=120.0)
    try:
        yield (live_server, session_id)
    finally:
        httpx.delete(f"{live_server}/v1/sessions/{session_id}", timeout=120.0)
        if respawned is not None:
            respawned.terminate()


def test_hold_for_simulator(terminal_session: tuple[str, str]) -> None:
    base, session_id = terminal_session
    _PROOF.mkdir(parents=True, exist_ok=True)
    (_PROOF / "url.txt").write_text(f"{base}/c/{session_id}\n")
    deadline = time.monotonic() + 40 * 60
    while not (_PROOF / "done").exists() and time.monotonic() < deadline:
        time.sleep(1)
    log = _HOME / ".demo-log"
    (_PROOF / "demo-log.txt").write_text(log.read_text() if log.exists() else "")
