"""E2E: an edit too long to give a running Claude inline relaunches it on the new text.

Claude Code shows the model only a preview of hook context over its size cap, so the
runner relaunches the chat's Claude on the new instructions, carrying the thread over.
The chat shows no card, and the next reply follows the new text. A relaunch that fails
posts one plain line instead; the unit tests cover that path.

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
_RELAUNCH_FAILED_CODE = "instructions_relaunch_failed"
_RULE = f"Long rule {uuid.uuid4().hex[:8]}: sign replies as Grace."
# A mandate whose changed section alone is over the inline cap.
_LONG_RULES = "\n".join([_RULE, *(f"Step {n}: check the release notes." for n in range(400))])
_TAIL = "Step 399: check the release notes."


def _notices(lab: Lab, session_id: str) -> list[dict[str, object]]:
    return [item for item in lab.items(session_id) if _RELAUNCH_FAILED_CODE in json.dumps(item)]


def test_an_over_cap_edit_relaunches_claude_with_no_card(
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
    # The relaunch runs inside this turn, before the message is sent.
    requests = _turn_requests(lab, _turn(lab, session_id))
    # The relaunched Claude's prompt holds the whole new rule, its last step included.
    assert requests and all(_RULE in body and _TAIL in body for body in requests)
    assert _notices(lab, session_id) == []

    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(f"{lab.proxies.client.url}/c/{session_id}")
            sync_api.expect(page.get_by_text("Continue.")).to_be_visible(timeout=60_000)
            sync_api.expect(
                page.get_by_role(
                    "button", name="Claude may not see all of the updated instructions"
                )
            ).to_have_count(0)
            sync_api.expect(page.get_by_text("still on its old instructions")).to_have_count(0)
        finally:
            browser.close()
