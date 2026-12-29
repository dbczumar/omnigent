r"""UI journey: an untouched new-session page starts the session in the mode its chip shows.

Until someone picks a mode, the page's Claude Code chip read Manual (the mode the last
create launched with, or the plain default on a first visit) while the create sent no
``--permission-mode``, so the session started in whatever the host's own Claude Code
settings default to. The chip has to name the mode that applies: Auto, sent as a flag.

The rig drives the real create path: the real SPA on a spawned server and a real
``omnigent host`` whose Claude Code settings default to Manual, so a create that left the
mode to the host would come up in Manual under an Auto chip. The checks read the chip,
the launch args the create stored, and the mode Claude Code reports once it starts.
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
# Create -> host launches a runner -> Claude Code starts and reports its mode.
_MODE_REPORT_TIMEOUT_S = 120.0


@pytest.fixture
def manual_default_host(
    live_server: str, mock_llm_server_url: str, tmp_path: Path
) -> Iterator[subprocess.Popen[str]]:
    """A real ``omnigent host`` whose Claude Code settings default to Manual.

    :param live_server: Spawned server fixture; the host connects to it.
    :param mock_llm_server_url: Where Claude Code's model calls go.
    :param tmp_path: Holds the host's Claude Code config and its log.
    :returns: The running host process (terminated on teardown).
    """
    claude_config = tmp_path / "claude-config"
    claude_config.mkdir()
    (claude_config / "settings.json").write_text(
        json.dumps({"permissions": {"defaultMode": "default"}})
    )
    (claude_config / ".claude.json").write_text(
        json.dumps({"hasCompletedOnboarding": True, "theme": "dark"})
    )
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
        resp = httpx.get(f"{live_server}/v1/hosts", timeout=5.0)
        if resp.status_code == 200 and resp.json().get("hosts"):
            break
        time.sleep(1.0)
    else:
        proc.terminate()
        raise RuntimeError(f"host never registered: {log_path.read_text()[-2000:]}")
    try:
        yield proc
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def _session(base_url: str, session_id: str) -> dict[str, object]:
    resp = httpx.get(f"{base_url}/v1/sessions/{session_id}", timeout=15.0)
    resp.raise_for_status()
    return resp.json()


def _pick_claude_code(page: Page) -> None:
    """Select the host's Claude Code harness in the landing agent picker."""
    agent_picker = page.get_by_test_id("new-chat-landing-agent-select")
    expect(agent_picker).to_be_enabled(timeout=60_000)
    agent_picker.click()
    claude_row = page.get_by_role("menuitem", name=re.compile(r"^Claude Code"))
    expect(claude_row.first).to_be_visible(timeout=30_000)
    claude_row.first.get_by_text("Edit", exact=True).click()
    expect(agent_picker).to_have_attribute("aria-label", re.compile("Claude Code"), timeout=30_000)
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(agent_picker).to_have_attribute("aria-expanded", "false")
    expect(page.locator("[data-radix-popper-content-wrapper]")).to_have_count(0)


# The options a create remembers: the mode it launched with, which nobody picked.
_LAUNCHED_MANUAL = {"claude-native": {"mode": "default", "modeChosen": ""}}


@pytest.mark.timeout(600)
@pytest.mark.parametrize("remembered", ["first-visit", "launched-manual"])
def test_untouched_new_session_page_starts_in_the_mode_its_chip_shows(
    page: Page, live_server: str, manual_default_host: subprocess.Popen[str], remembered: str
) -> None:
    base_url = live_server
    page.goto(f"{base_url}/")
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
    if remembered == "launched-manual":
        page.evaluate(
            "value => localStorage.setItem('omnigent:last-mode-by-harness', value)",
            json.dumps(_LAUNCHED_MANUAL),
        )
        page.reload()
        expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
    _pick_claude_code(page)

    chip = page.get_by_test_id("new-chat-landing-permission-chip")
    expect(chip).to_be_visible(timeout=30_000)
    expect(chip).to_have_accessible_name("Permission mode: Auto", timeout=30_000)

    page.get_by_test_id("new-chat-landing-input").fill("Say hello")
    submit = page.get_by_test_id("new-chat-landing-submit")
    expect(submit).to_be_enabled(timeout=30_000)
    submit.click()
    page.wait_for_url(lambda url: "/c/" in url and "temp:" not in url, timeout=90_000)
    created_id = page.url.rstrip("/").split("/c/")[-1].split("?")[0]

    try:
        assert _session(base_url, created_id).get("terminal_launch_args") == [
            "--permission-mode",
            "auto",
        ]
        # Claude Code itself starts in Auto, not the host settings' Manual.
        deadline = time.time() + _MODE_REPORT_TIMEOUT_S
        reported: object = None
        while time.time() < deadline:
            reported = _session(base_url, created_id).get("permission_mode")
            if reported is not None:
                break
            time.sleep(1.0)
        assert reported == "auto", f"session reports permission_mode={reported!r}"
    finally:
        httpx.delete(f"{base_url}/v1/sessions/{created_id}", timeout=10.0)
