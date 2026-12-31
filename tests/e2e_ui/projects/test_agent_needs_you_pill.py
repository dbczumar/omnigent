"""An agent waiting on the viewer says so on its sidebar row, and opening it opens that task.

Real server, built web app: an agent's board holds a task whose question routes to the
viewer. The agent's row carries a needs-you count. Clicking the row opens the agent's
thread with the right panel on that task. Answering it clears the row's count.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT
from tests.e2e_ui.projects.test_agent_chat_tasks_tab import _agent_thread_with_ask


@pytest.fixture(scope="module")
def board_server(
    built_spa: None, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[str, str]]:
    """A server with project boards on, answering each sidebar poll fresh."""
    root: Path = tmp_path_factory.mktemp("agent_needs_you_server")
    with isolated_local_server(
        root,
        env={
            "OMNIGENT_FEATURES": "factory,project_kanban",
            "OMNIGENT_WEB_UI_DIST": str(_BUILD_OUTPUT),
            "OMNIGENT_BUSY_CACHE_SECONDS": "0",
            "PYTHONPATH": server_pythonpath(_REPO_ROOT),
        },
        executable=server_executable(),
        cwd=compat_server_cwd(),
        health_timeout=180.0,
    ) as base_url:
        yield base_url, f"sqlite:///{root / 'chat.db'}"


@pytest.mark.browser_context_args(viewport={"width": 1440, "height": 900})
@pytest.mark.timeout(300)
def test_agent_row_pills_its_waiting_task_and_opens_on_it(
    page: Page, board_server: tuple[str, str]
) -> None:
    base_url, db_uri = board_server
    question = "OK to merge the export fix?"
    session_id, board, _asked_id = _agent_thread_with_ask(base_url, db_uri, question)

    page.goto(f"{base_url}/inbox")
    pill = page.get_by_test_id(f"sidebar-agent-{board}-needs-you")
    expect(pill).to_be_visible(timeout=60_000)
    expect(pill.get_by_test_id("attention-count")).to_have_text("1")
    if shots := os.environ.get("AGENT_NEEDS_YOU_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / "agent-needs-you-pill.png"))

    page.get_by_test_id(f"sidebar-agent-{board}").click()
    expect(page).to_have_url(f"{base_url}/c/{session_id}", timeout=30_000)
    detail = page.get_by_test_id("agent-task-detail-panel")
    expect(detail.get_by_text("Ship the export fix").first).to_be_visible(timeout=30_000)
    expect(detail.get_by_text(question).first).to_be_visible()
    if shots:
        page.screenshot(path=str(Path(shots) / "agent-needs-you-opened.png"))

    detail.get_by_role("textbox", name="Comment").fill("Yes, merge it.")
    detail.get_by_role("button", name="Comment", exact=True).click()
    expect(pill).to_have_count(0, timeout=30_000)
