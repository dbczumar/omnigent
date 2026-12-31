"""A new agent gets its first message even when the person moves on before its chat loads.

The New agent page starts the agent's session while the person types, so the first
message is sent by the browser, not saved with the create. The chat page sent it only
once the session had loaded; starting the next agent before that left it unsent, and
the agent never got it.

Real server, built web app and a real ``omnigent host`` running Claude Code on the mock LLM.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import time
import uuid
from collections.abc import Callable

import httpx
import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Route, expect

from tests.e2e_ui.start_session.test_agent_first_chat_defaults import claude_host  # noqa: F401

_DESKTOP = {"width": 1280, "height": 800}
_DELIVERY_TIMEOUT_S = 60.0


def _session_reads(session_id: str) -> Callable[[str], bool]:
    """Everything the chat page loads for the session: it, its items and its stream."""
    pattern = re.compile(rf"/v1/sessions/{session_id}(?:[/?]|$)")
    return lambda url: pattern.search(url) is not None


def _user_message_arrives(live_server: str, session_id: str, text: str) -> bool:
    deadline = time.monotonic() + _DELIVERY_TIMEOUT_S
    while time.monotonic() < deadline:
        response = httpx.get(f"{live_server}/v1/sessions/{session_id}/items", timeout=20)
        if response.status_code == 200 and text in json.dumps(response.json()):
            return True
        time.sleep(1)
    return False


@pytest.mark.sidebar_product_default
def test_starting_the_next_agent_before_the_chat_loads_still_sends_the_first_message(
    page: Page,
    live_server: str,
    claude_host: subprocess.Popen[str],  # noqa: F811
) -> None:
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/?new-agent=1")
    composer = page.get_by_test_id("new-chat-landing-input")
    expect(composer).to_be_editable(timeout=60_000)
    text = f"Summarize the open bugs {uuid.uuid4().hex[:6]}"
    # Typing starts the agent's session in the background; the send then opens it.
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/v1/sessions"),
        timeout=90_000,
    ) as warmed:
        composer.press_sequentially(text)
    assert warmed.value.ok, warmed.value.text()
    warm_session_id = warmed.value.json()["id"]

    # A slow session load: the chat can't finish loading before the person moves on.
    held: list[Route] = []
    chat_read = _session_reads(warm_session_id)

    def hold(route: Route) -> None:
        if route.request.method == "GET":
            held.append(route)
        else:
            route.continue_()

    page.route(chat_read, hold)
    page.get_by_test_id("new-chat-landing-submit").click()
    expect(page).to_have_url(re.compile(r"/c/[^/?]+$"), timeout=60_000)
    session_id = page.url.rsplit("/c/", 1)[1]
    assert session_id == warm_session_id

    page.get_by_test_id("sidebar-agents-new").click()
    expect(page).to_have_url(re.compile(r"/\?new-agent=1$"))
    # The chat is gone before it loaded; its reads go on now, to a page no longer there.
    assert held, "the chat's session reads were never held"
    page.unroute(chat_read)
    for route in held:
        with contextlib.suppress(PlaywrightError):
            route.continue_()

    assert _user_message_arrives(live_server, session_id, text), (
        f"{text!r} never reached the new agent's session {session_id}"
    )
