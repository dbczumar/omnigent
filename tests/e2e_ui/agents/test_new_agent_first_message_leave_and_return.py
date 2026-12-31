"""A new agent's first message shows at once when the person leaves the chat and comes back.

The first message is sent in the background while the chat is away. Coming back to the chat
must show the sent bubble straight away, stream the agent's reply in live, and never say the
turn stopped when it finished.

Real server, built web app and a real ``omnigent host`` running Claude Code on the mock LLM.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
import uuid

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.start_session.test_agent_first_chat_defaults import claude_host  # noqa: F401

_DESKTOP = {"width": 1280, "height": 800}
_REPLY_TIMEOUT_MS = 120_000
# Leaving and coming back should show the bubble at once; allow a little slack for paint.
_BUBBLE_ON_RETURN_MS = 2_000
_AWAY_S = 10


def _agent_replied(live_server: str, session_id: str) -> bool:
    response = httpx.get(f"{live_server}/v1/sessions/{session_id}/items", timeout=20)
    if response.status_code != 200:
        return False
    return '"role": "assistant"' in json.dumps(response.json())


@pytest.mark.sidebar_product_default
def test_first_message_shows_and_streams_after_leaving_and_returning(
    page: Page,
    live_server: str,
    claude_host: subprocess.Popen[str],  # noqa: F811
) -> None:
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/?new-agent=1")
    composer = page.get_by_test_id("new-chat-landing-input")
    expect(composer).to_be_editable(timeout=60_000)
    text = f"Summarize the open bugs {uuid.uuid4().hex[:6]}"
    composer.press_sequentially(text)
    page.get_by_test_id("new-chat-landing-submit").click()
    expect(page).to_have_url(re.compile(r"/c/[^/?]+$"), timeout=60_000)
    session_id = page.url.rsplit("/c/", 1)[1]
    chat_url = page.url

    # Leave within two seconds, through the sidebar.
    page.wait_for_timeout(2_000)
    page.get_by_test_id("sidebar-agents-new").click()
    expect(page).not_to_have_url(re.compile(r"/c/"), timeout=10_000)
    page.wait_for_timeout(_AWAY_S * 1_000)

    # Browser Back returns to the chat.
    page.go_back()
    expect(page).to_have_url(chat_url, timeout=10_000)

    # The sent bubble is on screen at once, not only once the server has stored it.
    bubble = page.get_by_text(text, exact=False).first
    expect(bubble).to_be_visible(timeout=_BUBBLE_ON_RETURN_MS)

    # The reply streams in live: no reload, and it arrives on the same page.
    deadline = time.monotonic() + _REPLY_TIMEOUT_MS / 1_000
    while time.monotonic() < deadline and not _agent_replied(live_server, session_id):
        time.sleep(1)
    assert _agent_replied(live_server, session_id), "the agent never replied"
    # A finished reply carries the reply actions menu.
    expect(page.get_by_test_id("reply-actions-menu").last).to_be_visible(timeout=_REPLY_TIMEOUT_MS)

    # A turn that finished is never reported as stopped.
    expect(page.get_by_test_id("turn-stopped-notice")).to_have_count(0)
    expect(page.get_by_text("stopped before finishing")).to_have_count(0)
