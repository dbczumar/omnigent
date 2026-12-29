"""A message sent from the page around another client's turn in the same chat goes out.

Two people in one chat: a turn the other person's page started streams to this phone-sized
page. Sent while that turn runs or right after it finishes, this page's message must go out
on the first tap, with no error card under the finished answer.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.conftest import configure_mock_llm

_COMPOSER = "Send a message…"
_WORKING = '[data-testid="working-indicator"]'
_USER = '[data-testid="message-bubble"][data-role="user"]'
_ASSISTANT = '[data-testid="message-bubble"][data-role="assistant"]'
# The page's turn sends the whole chat, so it routes to the other turn's spent queue and
# gets the mock's default reply.
_DEFAULT_REPLY = re.compile(r"^\s*Mock LLM response\s*$")


@pytest.mark.parametrize("when", ["while_it_runs", "after_it_finishes"])
def test_a_send_around_another_clients_turn_goes_out_first_time(
    page: Page,
    seeded_session: tuple[str, str],
    mock_llm_server_url: str,
    when: str,
) -> None:
    base_url, session_id = seeded_session
    other_text, mine = f"other-client-turn-{when}", f"page-turn-{when}"
    other_answer = f"the other client's answer {when}"
    configure_mock_llm(
        mock_llm_server_url,
        [{"text": other_answer, "delay": 6.0}],
        key=f"other_turn_{when}",
        match=other_text,
    )
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{base_url}/c/{session_id}")
    composer = page.get_by_placeholder(_COMPOSER)
    expect(composer).to_be_visible(timeout=30_000)

    other = page.context.browser.new_context(viewport={"width": 1400, "height": 900})
    try:
        other_page = other.new_page()
        other_page.goto(f"{base_url}/c/{session_id}")
        other_composer = other_page.get_by_placeholder(_COMPOSER)
        expect(other_composer).to_be_visible(timeout=30_000)
        other_composer.fill(other_text)
        other_page.get_by_role("button", name="Send", exact=True).click()

        if when == "after_it_finishes":
            expect(page.locator(_ASSISTANT).filter(has_text=other_answer)).to_be_visible(
                timeout=30_000
            )
        else:
            expect(page.locator(_USER).filter(has_text=other_text)).to_be_visible(timeout=30_000)
            expect(page.locator(_WORKING)).to_be_visible(timeout=30_000)
        composer.fill(mine)
        page.get_by_role("button", name="Send", exact=True).click()

        expect(page.locator(_USER).filter(has_text=mine)).to_be_visible(timeout=30_000)
        expect(page.locator(_ASSISTANT).filter(has_text=_DEFAULT_REPLY)).to_have_count(
            1, timeout=30_000
        )
        expect(composer).to_have_value("")
        expect(page.get_by_text("Something went wrong")).to_have_count(0)
        expect(other_page.locator(_USER).filter(has_text=mine)).to_be_visible(timeout=30_000)
        if shots := os.environ.get("TWO_CLIENTS_SCREENSHOT_DIR"):
            page.screenshot(path=str(Path(shots) / f"two-clients-{when}.png"))
    finally:
        other.close()
