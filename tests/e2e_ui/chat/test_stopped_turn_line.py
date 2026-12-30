"""A turn the person stops ends on a visible "Stopped" line with Continue, which a reload keeps.

Stopping a turn before the agent answered left the person's message as the last thing on
the page, with nothing to say whether the agent had stopped, crashed or was still working.
"""

from __future__ import annotations

import os

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.polling import poll_until
from tests.e2e_ui.conftest import configure_mock_llm

_MARKER = "stopped-turn-line"
# Far longer than the test, so only the Stop ends the turn.
_HELD_REPLY = {"text": "The long report, finally finished.", "delay": 300}
_STOPPED = '[data-testid="turn-stopped-by-you"]'


def _server_status(base_url: str, session_id: str) -> str | None:
    resp = httpx.get(f"{base_url}/v1/sessions/{session_id}", timeout=10.0)
    resp.raise_for_status()
    return resp.json().get("status")


@pytest.mark.parametrize("viewport", [(1440, 900), (390, 844)], ids=["desktop", "phone"])
def test_a_stopped_turn_ends_on_a_stopped_line_that_survives_a_reload(
    page: Page,
    seeded_session: tuple[str, str],
    mock_llm_server_url: str,
    viewport: tuple[int, int],
) -> None:
    base_url, session_id = seeded_session
    # An agent's thread shows only the conversation, the view people stop turns from.
    httpx.patch(
        f"{base_url}/v1/sessions/{session_id}",
        json={"labels": {"omni_agent_thread": "agent-board"}},
        timeout=20.0,
    ).raise_for_status()
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    configure_mock_llm(mock_llm_server_url, [_HELD_REPLY] * 3, match=_MARKER)
    page.goto(f"{base_url}/c/{session_id}")

    composer = page.get_by_role("textbox", name="Message the agent")
    expect(composer).to_be_editable(timeout=60_000)
    composer.fill(f"Write a long report. {_MARKER}")
    # A phone keyboard's Enter adds a line, so send the way a person on either would.
    page.get_by_role("button", name="Send", exact=True).click()
    stop = page.get_by_role("button", name="Interrupt", exact=True)
    expect(stop).to_be_visible(timeout=60_000)
    poll_until(lambda: _server_status(base_url, session_id) == "running", timeout_s=60)
    stop.click()
    poll_until(lambda: _server_status(base_url, session_id) == "idle", timeout_s=60)

    for moment in ("after Stop", "after a reload"):
        line = page.locator(_STOPPED)
        expect(line, f"no Stopped line {moment}").to_be_visible(timeout=30_000)
        expect(line).to_contain_text("Stopped")
        expect(line.get_by_role("button", name="Continue")).to_be_visible()
        # Nothing still claims the stopped turn is running.
        expect(page.get_by_test_id("working-indicator")).to_have_count(0)
        expect(page.get_by_text("The long report, finally finished.")).to_have_count(0)
        if shots := os.environ.get("STOPPED_TURN_SCREENSHOT_DIR"):
            page.screenshot(path=f"{shots}/{viewport[0]}-{moment.replace(' ', '-')}.png")
        if moment == "after Stop":
            page.reload()
