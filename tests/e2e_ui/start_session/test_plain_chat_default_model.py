r"""UI journey: a plain new chat starts on the host's strongest model at Medium.

Every create saves the model and effort it launched with, picked or not. A plain
chat then seeded from that saved value, so it opened on the host's own default
(Haiku) or on whatever an earlier chat happened to launch with, at Default
effort. Until the person picks, a new chat now shows, and runs, the strongest
model the host offers at Medium; a model or effort they picked is kept. That holds
while Claude Code runs only its own built-in default: one the user configured (a
settings or launch pin) is kept instead, as the CLI would.

The rig drives the real path: the real SPA on a spawned server and a real
``omnigent host`` whose Claude Code lists its models, so the send launches a real
Claude Code terminal against the mock LLM.
"""

from __future__ import annotations

import json
import re
import subprocess
import time

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.start_session.test_agent_first_chat_defaults import (  # noqa: F401
    _LAUNCH_TIMEOUT_S,
    _checked_model,
    _close_menus,
    _online_host_id,
    _open_models,
    _session,
    claude_host,
)

_REMEMBERED = "omnigent:last-mode-by-harness"


def _landing(page: Page, base_url: str) -> None:
    page.goto(f"{base_url}/")
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)


def _send(page: Page, text: str) -> str:
    page.get_by_test_id("new-chat-landing-input").fill(text)
    submit = page.get_by_test_id("new-chat-landing-submit")
    expect(submit).to_be_enabled(timeout=30_000)
    submit.click()
    # The chat opens under a temporary id until the server's session exists.
    expect(page).to_have_url(re.compile(r"/c/(?!temp:)[^/?#]+"), timeout=60_000)
    return re.search(r"/c/([^/?#]+)", page.url).group(1)  # type: ignore[union-attr]


def _launched(base_url: str, session_id: str) -> dict[str, object]:
    deadline = time.time() + _LAUNCH_TIMEOUT_S
    session = _session(base_url, session_id)
    while time.time() < deadline and not session.get("runner_id"):
        time.sleep(1.0)
        session = _session(base_url, session_id)
    return session


@pytest.mark.timeout(600)
def test_a_plain_chat_starts_on_the_strongest_model_at_medium_and_keeps_a_pick(
    page: Page,
    live_server: str,
    claude_host: subprocess.Popen[str],  # noqa: F811
) -> None:
    base_url = live_server
    host_id = _online_host_id(base_url)
    defaults = httpx.get(
        f"{base_url}/v1/hosts/{host_id}/harnesses/claude-native/chat-defaults", timeout=60.0
    )
    defaults.raise_for_status()
    strongest = defaults.json()["model"]
    assert strongest and defaults.json()["effort"] == "medium", defaults.json()
    rows = httpx.get(
        f"{base_url}/v1/hosts/{host_id}/harnesses/claude-native/model-options", timeout=60.0
    ).json()["models"]
    # The rig's Claude Code has no settings or launch pin: only its built-in default.
    assert not any(row.get("configuredDefault") for row in rows), rows
    # The host's default row means "Default" (no pin), so the pick is another concrete row.
    other = next(
        row["id"]
        for row in rows
        if row["id"] not in (strongest, "default") and not row.get("isDefault")
    )

    # An earlier create saved what it launched with, but nobody picked it.
    _landing(page, base_url)
    page.evaluate(
        "([key, value]) => localStorage.setItem(key, value)",
        [_REMEMBERED, json.dumps({"claude-native": {"model": other, "effort": ""}})],
    )
    _landing(page, base_url)
    _open_models(page)
    expect(page.get_by_test_id("new-chat-landing-agent-effort-medium")).to_have_attribute(
        "aria-checked", "true", timeout=30_000
    )
    assert _checked_model(page) == strongest
    _close_menus(page)

    # The chat runs what the page showed.
    session = _launched(base_url, _send(page, "Say hello"))
    assert session.get("model_override") == strongest, session
    assert session.get("reasoning_effort") == "medium", session

    # A model and effort the person picks are kept for the next new chat.
    _landing(page, base_url)
    _open_models(page)
    page.get_by_test_id(f"new-chat-landing-agent-model-{other}").click()
    _close_menus(page)
    _open_models(page)
    page.get_by_test_id("new-chat-landing-agent-effort-high").click()
    _close_menus(page)
    page.reload()
    expect(page.get_by_test_id("new-chat-landing-input")).to_be_visible(timeout=30_000)
    _open_models(page)
    expect(page.get_by_test_id("new-chat-landing-agent-effort-high")).to_have_attribute(
        "aria-checked", "true", timeout=30_000
    )
    assert _checked_model(page) == other
    _close_menus(page)
    session = _launched(base_url, _send(page, "Say hello again"))
    assert session.get("model_override") == other, session
    assert session.get("reasoning_effort") == "high", session
