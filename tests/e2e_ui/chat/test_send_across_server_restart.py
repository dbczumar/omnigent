"""A message sent while the server is down waits for it, then reaches the transcript once.

A deploy restarts the server. A message sent during that window must not vanish: it stays
visible as one waiting line, goes out once the server is back, and is answered. A deploy can
keep the server down for tens of seconds, and the runner reattaching after it refuses the resend
as ``wrong_replica`` until it does, so the wait must hold through both.
"""

from __future__ import annotations

import os
import signal
import time
from collections.abc import Iterator

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.polling import poll_until
from tests.e2e_ui.conftest import _server_state, configure_mock_llm

_MARKER = "send-across-restart"
_REPLY = {"text": "Answered after the restart."}
_WAITING_TITLE = "Reconnecting to the server"
_RESTART_TOAST = "Omnigent is restarting"
_QUEUED_CHIP = "Waiting for server"
# A phone row also holds the grip and the 44px action buttons, which leave the message about
# 40% of the strip.
_MIN_MESSAGE_SHARE_OF_STRIP = 0.3
# Past the ten-second mark a deploy restart can reach.
_LONG_OUTAGE_S = 20


def _server_reachable(base_url: str) -> bool:
    try:
        httpx.get(f"{base_url}/v1/me", timeout=2.0)
    except httpx.HTTPError:
        return False
    return True


def _stored_user_turns(base_url: str, session_id: str, text: str) -> int:
    """How many user messages the server stored with *text*, however the page shows them."""
    items = httpx.get(
        f"{base_url}/v1/sessions/{session_id}/items", params={"limit": 100}, timeout=20.0
    ).json()["data"]
    return sum(
        1
        for item in items
        if item.get("role") == "user"
        and any(text in part.get("text", "") for part in item.get("content", []))
    )


def _stop_server(base_url: str) -> None:
    pid = int(_server_state["pid"])  # type: ignore[arg-type]
    os.kill(pid, signal.SIGTERM)
    poll_until(lambda: not _server_reachable(base_url), timeout_s=60)


@pytest.fixture
def server_comes_back(seeded_agent_thread: tuple[str, str]) -> Iterator[tuple[str, str]]:
    """The seeded thread, with the server restarted afterwards if a failure left it down.

    The server is shared by the shard, so one left stopped fails every later test in it.
    """
    yield seeded_agent_thread
    restart_server = _server_state.get("restart_server")
    if callable(restart_server) and not _server_reachable(seeded_agent_thread[0]):
        restart_server()


@pytest.mark.timeout(300)
@pytest.mark.parametrize("viewport", [(1440, 900), (390, 844)], ids=["desktop", "phone"])
def test_a_message_sent_during_a_server_restart_is_answered_once(
    page: Page,
    server_comes_back: tuple[str, str],
    mock_llm_server_url: str,
    viewport: tuple[int, int],
) -> None:
    base_url, session_id = server_comes_back
    restart_server = _server_state.get("restart_server")
    if not callable(restart_server):
        pytest.skip("requires the locally spawned restartable server")
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    configure_mock_llm(mock_llm_server_url, [_REPLY], match=_MARKER)
    page.goto(f"{base_url}/c/{session_id}")
    composer = page.get_by_role("textbox", name="Message the agent")
    expect(composer).to_be_editable(timeout=60_000)

    _stop_server(base_url)
    text = f"Ship the deploy notes. {_MARKER}"
    composer.fill(text)
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.get_by_text(_WAITING_TITLE)).to_be_visible(timeout=30_000)
    expect(page.get_by_text(_WAITING_TITLE)).to_have_count(1)
    # The banner shows the restart toast after three consecutive failed requests. Report three
    # now, the same signal the app derives from the failed sends, so the toast would show here.
    page.evaluate(
        "for (let i = 0; i < 3; i++) window.dispatchEvent(new Event('omnigent:server-restart'))"
    )
    expect(page.get_by_text(_WAITING_TITLE)).to_have_count(1)
    expect(page.get_by_text(_RESTART_TOAST)).to_be_hidden()
    expect(page.get_by_test_id("working-indicator")).to_have_count(0)
    expect(page.get_by_text(_QUEUED_CHIP)).to_be_visible()
    _shot(page, viewport, "waiting")
    if viewport[0] < 768:
        _assert_message_keeps_its_line(page, text)

    restart_server()
    expect(page.get_by_text("Answered after the restart.")).to_be_visible(timeout=120_000)
    expect(page.get_by_text(_WAITING_TITLE)).to_have_count(0)
    poll_until(lambda: _stored_user_turns(base_url, session_id, _MARKER) == 1, timeout_s=60)
    expect(page.get_by_test_id("working-indicator")).to_have_count(0, timeout=60_000)
    _shot(page, viewport, "answered")

    page.reload()
    expect(page.get_by_text("Answered after the restart.")).to_be_visible(timeout=60_000)
    expect(page.get_by_test_id("working-indicator")).to_have_count(0)
    assert _stored_user_turns(base_url, session_id, _MARKER) == 1
    _shot(page, viewport, "after-reload")


@pytest.mark.timeout(420)
@pytest.mark.parametrize("viewport", [(1440, 900), (390, 844)], ids=["desktop", "phone"])
def test_a_message_sent_during_a_long_server_restart_is_answered_once(
    page: Page,
    server_comes_back: tuple[str, str],
    mock_llm_server_url: str,
    viewport: tuple[int, int],
) -> None:
    base_url, session_id = server_comes_back
    restart_server = _server_state.get("restart_server")
    if not callable(restart_server):
        pytest.skip("requires the locally spawned restartable server")
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    configure_mock_llm(mock_llm_server_url, [_REPLY], match=_MARKER)
    page.goto(f"{base_url}/c/{session_id}")
    composer = page.get_by_role("textbox", name="Message the agent")
    expect(composer).to_be_editable(timeout=60_000)

    text = f"Ship the deploy notes. {_MARKER}"
    composer.fill(text)
    _stop_server(base_url)
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.get_by_text(_WAITING_TITLE)).to_be_visible(timeout=30_000)
    expect(page.get_by_text(_WAITING_TITLE)).to_have_count(1)
    _shot(page, viewport, "long-waiting")

    time.sleep(_LONG_OUTAGE_S)
    expect(page.get_by_text(_WAITING_TITLE)).to_have_count(1)
    expect(page.get_by_text(_QUEUED_CHIP)).to_be_visible()

    restart_server()
    expect(page.get_by_text("Answered after the restart.")).to_be_visible(timeout=120_000)
    expect(page.get_by_text(_WAITING_TITLE)).to_have_count(0)
    expect(page.get_by_text("Something went wrong")).to_have_count(0)
    expect(page.get_by_text("Send failed")).to_have_count(0)
    poll_until(lambda: _stored_user_turns(base_url, session_id, _MARKER) == 1, timeout_s=60)
    expect(page.get_by_test_id("working-indicator")).to_have_count(0, timeout=60_000)
    _shot(page, viewport, "long-answered")

    page.reload()
    expect(page.get_by_text("Answered after the restart.")).to_be_visible(timeout=60_000)
    expect(page.get_by_test_id("working-indicator")).to_have_count(0)
    assert _stored_user_turns(base_url, session_id, _MARKER) == 1
    _shot(page, viewport, "long-after-reload")


def _assert_message_keeps_its_line(page: Page, text: str) -> None:
    """On a phone the held message keeps a full first line and the status sits below it."""
    strip = page.get_by_test_id("composer-queued-strip")
    message = strip.get_by_title(text, exact=True)
    status = strip.get_by_text(_QUEUED_CHIP, exact=True)
    strip_box = strip.bounding_box()
    message_box = message.bounding_box()
    status_box = status.bounding_box()
    assert strip_box and message_box and status_box, "queued row has no layout box"
    assert message_box["width"] > _MIN_MESSAGE_SHARE_OF_STRIP * strip_box["width"], (
        f"message text is {message_box['width']:.0f}px of a {strip_box['width']:.0f}px strip"
    )
    assert status_box["y"] >= message_box["y"] + message_box["height"] - 1, (
        f"status at y={status_box['y']:.0f} shares the message's line (y={message_box['y']:.0f})"
    )


def _shot(page: Page, viewport: tuple[int, int], moment: str) -> None:
    shots = os.environ.get("SEND_ACROSS_RESTART_SCREENSHOT_DIR")
    if shots:
        page.screenshot(path=f"{shots}/{viewport[0]}-{moment}.png")
