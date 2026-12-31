r"""UI journey: an agent's first chat shows, before the first send, what it then runs.

An agent with no chat yet opens on the new-session page, where no session exists
until the first send. The page used to show the host's own default model with
"Default" effort, a pick made there was gone after a reload, and the server then
pinned the strongest model at Medium on the first launch, so the chip changed by
itself after the first send.

The rig drives the real path: the real SPA on a spawned server, an agent made
through the API, and a real ``omnigent host`` whose Claude Code lists its models,
so the first send launches a real Claude Code terminal against the mock LLM.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

_REPO_ROOT = Path(__file__).resolve().parents[3]
_HOST_ONLINE_TIMEOUT_S = 60.0
_LAUNCH_TIMEOUT_S = 120.0
_MOCK_GATEWAY_TIER_MODELS = {
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "mock-gateway-claude-opus-5",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "mock-gateway-claude-sonnet-5",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "mock-gateway-claude-haiku-5",
}


def start_claude_host(
    live_server: str, mock_llm_server_url: str, tmp_path: Path, *, log_name: str = "host.log"
) -> subprocess.Popen[str]:
    """Start a real ``omnigent host`` running Claude Code against the mock LLM, once online.

    Started again with the same *tmp_path*, it is the same host coming back.
    """
    claude_config = tmp_path / "claude-config"
    claude_config.mkdir(exist_ok=True)
    (claude_config / ".claude.json").write_text(
        json.dumps({"hasCompletedOnboarding": True, "theme": "dark"})
    )
    env = {
        # An inherited ANTHROPIC_MODEL would read as the user's configured default, and
        # an inherited tier pin (e.g. a fable tier this fixture doesn't pin) would
        # change which picker rows the host lists.
        **{
            key: value
            for key, value in os.environ.items()
            if key != "ANTHROPIC_MODEL"
            and not (key.startswith("ANTHROPIC_DEFAULT_") and key.endswith("_MODEL"))
        },
        "OMNIGENT_SKIP_ONBOARD": "1",
        "CLAUDE_CONFIG_DIR": str(claude_config),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "ANTHROPIC_BASE_URL": mock_llm_server_url,
        "ANTHROPIC_AUTH_TOKEN": "mock-key",
        # The mock is a gateway, so the host drops picker rows that resolve to bare
        # Anthropic ids. Pinning each tier to a gateway-style id, as a real gateway
        # config does, keeps Claude Code's own picker launchable here.
        **_MOCK_GATEWAY_TIER_MODELS,
        # The runner gets only allowlisted host env, and its Claude Code needs the
        # same pins to launch the row the host listed.
        "OMNIGENT_RUNNER_ENV_PASSTHROUGH": ",".join(
            filter(
                None,
                [os.environ.get("OMNIGENT_RUNNER_ENV_PASSTHROUGH"), *_MOCK_GATEWAY_TIER_MODELS],
            )
        ),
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
    log_path = tmp_path / log_name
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
        # An earlier test's host on the same server stays listed, offline.
        if resp.status_code == 200 and any(
            host.get("status") == "online" for host in resp.json().get("hosts", [])
        ):
            break
        time.sleep(1.0)
    else:
        proc.terminate()
        raise RuntimeError(f"host never registered: {log_path.read_text()[-2000:]}")
    return proc


@pytest.fixture
def claude_host(
    live_server: str, mock_llm_server_url: str, tmp_path: Path
) -> Iterator[subprocess.Popen[str]]:
    """A real ``omnigent host`` running Claude Code against the mock LLM.

    :returns: The running host process (terminated on teardown).
    """
    proc = start_claude_host(live_server, mock_llm_server_url, tmp_path)
    try:
        yield proc
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def _online_host_id(base_url: str) -> str:
    """The connected host, not an earlier test's that the server still lists."""
    hosts = httpx.get(f"{base_url}/v1/hosts", timeout=5.0).json()["hosts"]
    return next(host["host_id"] for host in hosts if host.get("status") == "online")


def _session(base_url: str, session_id: str) -> dict[str, object]:
    resp = httpx.get(f"{base_url}/v1/sessions/{session_id}", timeout=15.0)
    resp.raise_for_status()
    return resp.json()


def _open_models(page: Page) -> None:
    """Open the landing picker's Claude Code model and effort menu."""
    picker = page.get_by_test_id("new-chat-landing-agent-select")
    expect(picker).to_be_enabled(timeout=60_000)
    # On a phone, an agent's empty chat keeps the picker in the bar's ⋯ and leaves
    # the bar's button mounted only as the menu's anchor.
    landing_actions = page.get_by_test_id("header-landing-actions")
    opener = picker.filter(visible=True).or_(landing_actions.filter(visible=True))
    expect(opener.first).to_be_visible(timeout=30_000)
    if landing_actions.is_visible():
        landing_actions.click()
        page.get_by_test_id("header-harness-entry").click()
    else:
        picker.click()
    claude_row = page.get_by_role("menuitem", name=re.compile(r"^Claude Code"))
    expect(claude_row.first).to_be_visible(timeout=30_000)
    claude_row.first.get_by_text("Edit", exact=True).click()
    expect(page.get_by_test_id("new-chat-landing-agent-models")).to_be_visible(timeout=30_000)


def _close_menus(page: Page) -> None:
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(page.locator("[data-radix-popper-content-wrapper]")).to_have_count(0)


def _checked_model(page: Page) -> str:
    """The model row checked in the open menu, by its test id suffix."""
    checked = page.locator('[data-testid^="new-chat-landing-agent-model-"][aria-checked="true"]')
    expect(checked).to_have_count(1, timeout=30_000)
    test_id = checked.get_attribute("data-testid") or ""
    return test_id.removeprefix("new-chat-landing-agent-model-")


@pytest.mark.timeout(600)
def test_an_agents_first_chat_shows_what_it_runs_and_keeps_a_pick_across_a_reload(
    page: Page, live_server: str, claude_host: subprocess.Popen[str]
) -> None:
    base_url = live_server
    name = f"Defaults agent {uuid.uuid4().hex[:6]}"
    created = httpx.post(f"{base_url}/v1/omni-agents", json={"name": name}, timeout=15.0)
    created.raise_for_status()
    agent = created.json()
    host_id = _online_host_id(base_url)
    expected = httpx.get(
        f"{base_url}/v1/hosts/{host_id}/harnesses/claude-native/agent-defaults",
        params={"project_id": agent["project_id"]},
        timeout=60.0,
    )
    landing = f"{base_url}/?project={name}"

    # Before any send, the menu checks the model and effort the first launch pins.
    page.goto(landing)
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
    _open_models(page)
    expect(page.get_by_test_id("new-chat-landing-agent-effort-medium")).to_have_attribute(
        "aria-checked", "true", timeout=30_000
    )
    shown_model = _checked_model(page)
    _close_menus(page)
    first_chip = page.get_by_test_id("new-chat-landing-agent-select").inner_text()
    expected.raise_for_status()
    assert shown_model == expected.json()["model"]
    assert "Medium" in first_chip, first_chip

    # A pick made before the first send survives a reload.
    _open_models(page)
    page.get_by_test_id("new-chat-landing-agent-effort-high").click()
    _close_menus(page)
    page.reload()
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
    _open_models(page)
    expect(page.get_by_test_id("new-chat-landing-agent-effort-high")).to_have_attribute(
        "aria-checked", "true", timeout=30_000
    )
    assert _checked_model(page) == shown_model
    _close_menus(page)

    # A saved model the host no longer lists falls back to the agent's default.
    page.evaluate(
        """key => {
          const picks = JSON.parse(localStorage.getItem(key) || "{}");
          for (const project of Object.values(picks))
            for (const pick of Object.values(project)) pick.model = "claude-retired-model";
          localStorage.setItem(key, JSON.stringify(picks));
        }""",
        "omnigent:agent-composer-picks",
    )
    page.reload()
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
    _open_models(page)
    expect(page.get_by_test_id("new-chat-landing-agent-effort-high")).to_have_attribute(
        "aria-checked", "true", timeout=30_000
    )
    assert _checked_model(page) == shown_model
    _close_menus(page)
    chip_before = page.get_by_test_id("new-chat-landing-agent-select").inner_text()

    page.get_by_test_id("new-chat-landing-input").fill("Say hello")
    submit = page.get_by_test_id("new-chat-landing-submit")
    expect(submit).to_be_enabled(timeout=30_000)
    submit.click()
    # The optimistic /c/temp:<id> URL comes first; wait for the real session id.
    expect(page).to_have_url(re.compile(r"/c/(?!temp:)[^/?#]+"), timeout=60_000)
    session_id = re.search(r"/c/(?!temp:)([^/?#]+)", page.url).group(1)  # type: ignore[union-attr]

    # The session runs what the page showed, so the chip doesn't change by itself.
    deadline = time.time() + _LAUNCH_TIMEOUT_S
    session = _session(base_url, session_id)
    while time.time() < deadline and not session.get("runner_id"):
        time.sleep(1.0)
        session = _session(base_url, session_id)
    assert session.get("model_override") == shown_model, session
    assert session.get("reasoning_effort") == "high", session
    rows = httpx.get(
        f"{base_url}/v1/hosts/{host_id}/harnesses/claude-native/model-options", timeout=60.0
    ).json()["models"]
    shown_row = next(row for row in rows if row["id"] == shown_model)
    while time.time() < deadline and not session.get("llm_model"):
        time.sleep(2.0)
        session = _session(base_url, session_id)
    assert session.get("llm_model") == shown_row["model"], session
    chip_after = page.get_by_test_id("composer-agent-config-value")
    expect(chip_after).to_have_text(
        re.compile(re.escape(shown_row["displayName"]) + r".*High"), timeout=60_000
    )
    assert shown_row["displayName"] in chip_before, chip_before
