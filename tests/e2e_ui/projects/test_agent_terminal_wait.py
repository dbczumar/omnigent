"""An agent's Waiting on you lists a session parked on a prompt only its terminal can answer.

Real server, built web app: one of an agent's sessions reports a running turn
parked on a terminal prompt, through the same status route a native forwarder
posts to. No web card exists for that prompt, yet the agent chat's Tasks tab
counts it, names it without host paths, and opens that session's Terminal view.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.e2e_ui.projects.test_agent_approvals_past_first_page import _agent_session
from tests.e2e_ui.projects.test_agent_chat_tasks_tab import (  # noqa: F401
    _AGENT_THREAD_LABEL,
    _DESKTOP,
    _post,
    board_server,
)


def _park_on_terminal_prompt(base_url: str, session_id: str, blocked_on: str) -> None:
    httpx.post(
        f"{base_url}/v1/sessions/{session_id}/events",
        json={
            "type": "external_session_status",
            "data": {"status": "running", "blocked_on": blocked_on},
        },
        timeout=10.0,
    ).raise_for_status()


@_DESKTOP
@pytest.mark.timeout(300)
def test_a_terminal_only_prompt_waits_on_you_and_opens_the_terminal(
    page: Page,
    board_server: tuple[str, str],  # noqa: F811
) -> None:
    base_url, _db_uri = board_server
    board = str(
        _post(
            base_url,
            "/v1/projects",
            {"name": f"agent-{uuid.uuid4().hex[:6]}", "config": {"host_type": "managed"}},
        )["id"]
    )
    httpx.put(
        f"{base_url}/v1/projects/{board}/factory", json={"enabled": True}, timeout=30.0
    ).raise_for_status()
    worker = _agent_session(base_url, board)
    thread = _agent_session(base_url, board, {_AGENT_THREAD_LABEL: board})
    _park_on_terminal_prompt(
        base_url,
        worker,
        "PreToolUse hook failed: bash: /srv/host/home/hooks/check.sh: No such file"
        " · approve Write: /srv/host/repo/test_release_notes.py",
    )

    page.goto(f"{base_url}/c/{thread}")
    expect(page.get_by_role("tab", name="Tasks 1 waiting on you")).to_be_visible(timeout=60_000)
    wait = page.get_by_test_id("global-tasks-needs-you").get_by_test_id(
        f"agent-terminal-wait-{worker}"
    )
    expect(wait).to_be_visible(timeout=30_000)
    expect(wait).to_contain_text(
        "Waiting for you in the agent's terminal (approve Write: test_release_notes.py)."
    )
    expect(wait).not_to_contain_text("/srv/")
    expect(wait).not_to_contain_text("hook")
    if shots := os.environ.get("E2E_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-terminal-wait.png"))

    wait.get_by_role("button", name="Open Terminal view").click()
    expect(page).to_have_url(f"{base_url}/c/{worker}?view=terminal", timeout=15_000)
