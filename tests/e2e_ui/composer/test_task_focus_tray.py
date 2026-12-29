"""E2E: a chat focused on a task tells the agent which task each message is about.

The task tray above the composer reads "Chatting about T-<n> · <title>". While it shows, each
sent message carries a trailing focused-task hint that the agent's turn receives, and
the user's bubble shows only what they typed. × ends the focus, and the next message
goes out without the hint. Real server and SPA; the mock LLM routes on the hint text,
so its reply proves the turn's input named the task.
"""

from __future__ import annotations

import json
import re

import httpx
from playwright.sync_api import Page, expect

from tests.e2e_ui.conftest import configure_mock_llm

_TASK = {
    "projectId": "proj_e2e",
    "ticketId": "tick_e2e",
    "number": 17,
    "title": "Ship the payments retry",
}
_HINT_START = '[Focused task: T-17 "Ship the payments retry" project=proj_e2e ticket=tick_e2e;'
_FOCUSED_MSG = "sentinel-task-focus-5a1c where does it stand"
_FOCUSED_REPLY = "sentinel-task-reply-c83e"
_UNFOCUSED_MSG = "sentinel-task-unfocus-27d9 anything else"


def _user_bubble(page: Page, text: str):
    return page.locator('[data-testid="message-bubble"][data-role="user"]').filter(has_text=text)


def _send(page: Page, text: str) -> None:
    composer = page.get_by_label("Message the agent")
    expect(composer).to_be_visible()
    composer.fill(text)
    page.get_by_role("button", name="Send", exact=True).click()


def _sent_texts(base_url: str, session_id: str) -> list[str]:
    items = httpx.get(f"{base_url}/v1/sessions/{session_id}/items", timeout=10.0).json()
    texts: list[str] = []
    for item in items.get("data", []):
        data = item.get("data") or item
        if data.get("role") != "user":
            continue
        texts.extend(
            block["text"]
            for block in data.get("content", [])
            if block.get("type") == "input_text" and isinstance(block.get("text"), str)
        )
    return texts


def test_focused_task_rides_on_each_message_until_cleared(
    page: Page,
    seeded_session: tuple[str, str],
    mock_llm_server_url: str,
) -> None:
    base_url, session_id = seeded_session
    configure_mock_llm(
        mock_llm_server_url,
        [{"text": _FOCUSED_REPLY}],
        key="task-focus",
        match=_HINT_START,
    )
    page.add_init_script("localStorage.setItem('omnigent:background-session-titles', 'off')")
    # The focus a Tasks-tab click records, scoped to this chat and browser tab.
    stored = json.dumps(json.dumps(_TASK))
    page.add_init_script(f"sessionStorage.setItem('omnigent.taskFocus.{session_id}', {stored})")
    page.goto(f"{base_url}/c/{session_id}")

    tray = page.get_by_test_id("composer-task-tray")
    # The flex gap draws the space after "·", so the text nodes carry none; check each part.
    expect(tray).to_contain_text("Chatting about T-17 ·", timeout=30_000)
    expect(page.get_by_test_id("composer-task-tray-open")).to_have_text(_TASK["title"])

    _send(page, _FOCUSED_MSG)
    assistant = page.locator('[data-testid="message-bubble"][data-role="assistant"]')
    expect(assistant.filter(has_text=_FOCUSED_REPLY)).to_be_visible(timeout=60_000)
    # The bubble reads as typed; the hint is for the agent only.
    bubble = _user_bubble(page, _FOCUSED_MSG)
    expect(bubble).to_have_count(1)
    expect(bubble).not_to_contain_text("Focused task")
    focused = [text for text in _sent_texts(base_url, session_id) if _FOCUSED_MSG in text]
    assert len(focused) == 1 and focused[0].rstrip().endswith("]"), focused
    assert _HINT_START in focused[0], focused

    page.get_by_role("button", name="Stop chatting about this task").click()
    expect(tray).to_have_count(0)
    expect(page.get_by_test_id("working-indicator")).to_have_count(0, timeout=60_000)
    _send(page, _UNFOCUSED_MSG)
    expect(_user_bubble(page, _UNFOCUSED_MSG)).to_be_visible(timeout=30_000)
    expect(assistant.nth(1)).to_have_text(re.compile(r"\S"), timeout=60_000)
    unfocused = [text for text in _sent_texts(base_url, session_id) if _UNFOCUSED_MSG in text]
    assert unfocused == [_UNFOCUSED_MSG], unfocused
