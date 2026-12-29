"""E2E: an edit too long to give a running Claude inline says so, and a new chat gets it all.

Claude Code shows the model only a preview of hook context over its size cap. When even
the changed sections are over it, the chat gets a plain notice. There is no relaunch
button: a resumed Claude resends the system prompt it recorded at its first request, so
only a fresh launch carries the whole new text, which is what a new chat does.

Runs the resilience lab (real server with Factory on, the real ``omnigent host`` daemon,
the real Claude Code TUI and the shared mock model) and drives the built SPA in Chrome.
"""

from __future__ import annotations

import json
import shutil
import time
import uuid
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.e2e.resilience.lab.lab import Lab
from tests.e2e.resilience.test_instruction_edit_reaches_running_claude_e2e import (
    _edit_rules,
    _omni_agent,
    _turn,
    _turn_requests,
)

sync_api = pytest.importorskip("playwright.sync_api")

_SPA = Path(__file__).resolve().parents[3] / "omnigent" / "server" / "static" / "web-ui"
_CHROME = "/usr/bin/google-chrome"
_NOTICE_CODE = "instructions_update_preview_only"
_RULE = f"Long rule {uuid.uuid4().hex[:8]}: sign replies as Grace."
# A mandate whose changed section alone is over the inline cap.
_LONG_RULES = "\n".join([_RULE, *(f"Step {n}: check the release notes." for n in range(400))])
_TAIL = "Step 399: check the release notes."


def _notices(lab: Lab, session_id: str) -> list[dict[str, object]]:
    return [item for item in lab.items(session_id) if _NOTICE_CODE in json.dumps(item)]


def test_an_over_cap_edit_says_so_and_a_new_chat_gets_the_whole_text(
    lab_factory: Callable[..., Lab],
) -> None:
    if not (_SPA / "index.html").is_file() or shutil.which(_CHROME) is None:
        pytest.skip("needs the built SPA and Chrome")
    lab = lab_factory(server_env={"OMNIGENT_FEATURES": "factory"})
    agent = _omni_agent(lab)
    session_id = lab.create_session("claude", project_id=agent)
    _turn(lab, session_id)

    _edit_rules(lab, agent, _LONG_RULES)
    # The server pushes the edit to the runner in the background, with no read-back.
    time.sleep(2.0)  # custom-lint: disable=sleep-then-assert -- no read-back
    _turn(lab, session_id)
    deadline = time.monotonic() + 30
    while not _notices(lab, session_id) and time.monotonic() < deadline:
        time.sleep(0.5)  # custom-lint: disable=sleep-then-assert -- polled until it lands
    assert len(_notices(lab, session_id)) == 1

    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(f"{lab.proxies.client.url}/c/{session_id}")
            notice = page.get_by_role(
                "button", name="Claude may not see all of the updated instructions"
            )
            sync_api.expect(notice).to_be_visible(timeout=60_000)
            notice.click()  # an info notice opens its message on click
            sync_api.expect(page.get_by_text("Start a new chat")).to_be_visible()
            sync_api.expect(page.get_by_role("button", name="Resume session")).to_have_count(0)
        finally:
            browser.close()

    # A later turn with no further edit posts no second notice.
    _turn(lab, session_id)
    assert len(_notices(lab, session_id)) == 1

    fresh = lab.create_session("claude", project_id=agent)
    requests = _turn_requests(lab, _turn(lab, fresh))
    # A fresh Claude's launch prompt holds the whole rule, its last step included.
    assert requests and all(_RULE in body and _TAIL in body for body in requests)
    assert not _notices(lab, fresh)
