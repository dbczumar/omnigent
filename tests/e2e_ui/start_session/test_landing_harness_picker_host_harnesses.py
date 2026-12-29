r"""UI journey: the new-session harness picker offers only what the chosen host can run.

On a host where Claude Code is the one harness that can launch, the picker used to keep an
"Other…" row that opened a list of harnesses the host can't run. The chat's own harness
menu already left those out. The new-session page now does the same: no "Other…" when
nothing else can run, and a host whose Codex is ready still lists Codex.

The rig is a real SPA on a spawned server and a real ``omnigent host``, so the readiness
the picker reads is the host's own report. Codex sits in a global install dir on this
machine, so the Claude-only host puts a ``codex`` that reports an unsupported version
first on its ``PATH``; the Codex host gets a Codex home with an API key instead.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

_REPO_ROOT = Path(__file__).resolve().parents[3]
_HOST_ONLINE_TIMEOUT_S = 60.0
_READINESS_TIMEOUT_S = 60.0


def _start_host(
    live_server: str, mock_llm_server_url: str, tmp_path: Path, *, codex_ready: bool
) -> subprocess.Popen[str]:
    claude_config = tmp_path / "claude-config"
    claude_config.mkdir()
    (claude_config / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True}))
    env = {
        **os.environ,
        "OMNIGENT_SKIP_ONBOARD": "1",
        "CLAUDE_CONFIG_DIR": str(claude_config),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "ANTHROPIC_BASE_URL": mock_llm_server_url,
        "ANTHROPIC_AUTH_TOKEN": "mock-key",
        "DISABLE_AUTOUPDATER": "1",
        "PYTHONPATH": os.pathsep.join(
            [
                str(_REPO_ROOT),
                str(_REPO_ROOT / "sdks" / "python-client"),
                str(_REPO_ROOT / "sdks" / "ui"),
                os.environ.get("PYTHONPATH", ""),
            ]
        ),
    }
    if codex_ready:
        codex_home = tmp_path / "codex-home"
        codex_home.mkdir()
        (codex_home / "auth.json").write_text(json.dumps({"OPENAI_API_KEY": "mock-key"}))
        env["CODEX_HOME"] = str(codex_home)
    else:
        fake_bin = tmp_path / "fake-bin"
        fake_bin.mkdir()
        fake_codex = fake_bin / "codex"
        fake_codex.write_text("#!/bin/sh\necho 'codex-cli 0.0.1'\n")
        fake_codex.chmod(0o755)
        env["PATH"] = os.pathsep.join([str(fake_bin), env.get("PATH", "")])
    log_path = tmp_path / "host.log"
    with open(log_path, "w") as handle:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "omnigent",
                "host",
                "--server",
                live_server,
                "--non-interactive",
            ],
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            text=True,
        )
    deadline = time.time() + _HOST_ONLINE_TIMEOUT_S
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"omnigent host exited: {log_path.read_text()[-2000:]}")
        hosts = _online_hosts(live_server)
        if hosts and hosts[0].get("configured_harnesses"):
            return proc
        time.sleep(1.0)
    proc.terminate()
    raise RuntimeError(f"host never reported readiness: {log_path.read_text()[-2000:]}")


def _online_hosts(base_url: str) -> list[dict[str, object]]:
    hosts = httpx.get(f"{base_url}/v1/hosts", timeout=5.0).json().get("hosts") or []
    return [host for host in hosts if host.get("status") == "online"]


@pytest.fixture(params=[False, True], ids=["claude-only", "with-codex"])
def host_with_harnesses(
    request: pytest.FixtureRequest, live_server: str, mock_llm_server_url: str, tmp_path: Path
) -> Iterator[bool]:
    """A real host; Codex is ready on it only for the ``with-codex`` case.

    :returns: Whether the host's Codex is ready.
    """
    codex_ready: bool = request.param
    proc = _start_host(live_server, mock_llm_server_url, tmp_path, codex_ready=codex_ready)
    try:
        yield codex_ready
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        # The server outlives this test; the next case must see only its own host online.
        deadline = time.time() + _HOST_ONLINE_TIMEOUT_S
        while _online_hosts(live_server) and time.time() < deadline:
            time.sleep(1.0)


def _configured_harnesses(base_url: str) -> dict[str, object]:
    deadline = time.time() + _READINESS_TIMEOUT_S
    while True:
        hosts = _online_hosts(base_url)
        assert len(hosts) == 1, hosts
        report = hosts[0].get("configured_harnesses") or {}
        if "codex-native" in report and "claude-native" in report:
            return report
        if time.time() > deadline:
            raise AssertionError(f"host readiness never listed both harnesses: {report}")
        time.sleep(1.0)


@pytest.mark.timeout(300)
def test_new_session_picker_offers_only_harnesses_the_host_can_run(
    page: Page, live_server: str, host_with_harnesses: bool
) -> None:
    codex_ready = host_with_harnesses
    report = _configured_harnesses(live_server)
    assert report["claude-native"] is True, report
    assert (report["codex-native"] is True) is codex_ready, report

    page.goto(f"{live_server}/")
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
    picker = page.get_by_test_id("new-chat-landing-agent-select")
    expect(picker).to_be_enabled(timeout=60_000)
    picker.click()
    claude_row = page.get_by_role("menuitem", name=re.compile(r"^Claude Code"))
    expect(claude_row.first).to_be_visible(timeout=30_000)

    codex_row = page.get_by_role("menuitem", name=re.compile(r"^Codex"))
    if codex_ready:
        expect(codex_row.first).to_be_visible(timeout=30_000)
    else:
        expect(codex_row).to_have_count(0)
    # Nothing else on this host can run, so there is nothing to put under Other….
    expect(page.get_by_test_id("new-chat-landing-harness-more")).to_have_count(0)
