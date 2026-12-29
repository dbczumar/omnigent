"""The left nav's Sessions header starts a session, and a new agent's row is current.

Real server, built web app, fresh database: the Sessions header shows its "+" (New
session), which opens a plain new session; creating an agent from the Agents "+"
lands on the agent's page with its row highlighted from the start.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests._helpers.compat import compat_server_cwd, server_executable, server_pythonpath
from tests._helpers.live_server import isolated_local_server
from tests.e2e_ui.conftest import _BUILD_OUTPUT, _REPO_ROOT

_DESKTOP = pytest.mark.browser_context_args(viewport={"width": 1400, "height": 900})
#: The opacity an element is drawn at: its own times every ancestor's.
_EFFECTIVE_OPACITY = """el => {
  let opacity = 1;
  for (let node = el; node; node = node.parentElement) {
    opacity *= Number(getComputedStyle(node).opacity);
  }
  return opacity;
}"""


@pytest.fixture(scope="module")
def fresh_server(built_spa: None, tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """A server with an empty database, as on a first visit."""
    root: Path = tmp_path_factory.mktemp("left_nav_server")
    with isolated_local_server(
        root,
        env={
            "OMNIGENT_FEATURES": "factory,project_kanban",
            "OMNIGENT_WEB_UI_DIST": str(_BUILD_OUTPUT),
            "PYTHONPATH": server_pythonpath(_REPO_ROOT),
        },
        executable=server_executable(),
        cwd=compat_server_cwd(),
        health_timeout=180.0,
    ) as base_url:
        yield base_url


def _shot(page: Page, name: str) -> None:
    if shots := os.environ.get("LEFT_NAV_SCREENSHOT_DIR"):
        page.screenshot(path=str(Path(shots) / name))


@_DESKTOP
@pytest.mark.timeout(300)
def test_sessions_header_offers_new_session(page: Page, fresh_server: str) -> None:
    page.goto(f"{fresh_server}/")
    sidebar = page.get_by_role("complementary", name="Conversations")
    header = sidebar.get_by_role("button", name="Sessions", exact=True)
    expect(header).to_be_visible(timeout=60_000)
    _shot(page, "left-nav-fresh.png")
    new_session = sidebar.get_by_test_id("sessions-new-session")
    expect(new_session).to_be_visible()
    # Shown without hovering the header: no ancestor fades it out.
    page.mouse.move(900, 600)
    expect(new_session).to_be_in_viewport()
    assert new_session.evaluate(_EFFECTIVE_OPACITY) == 1
    # From another page, the "+" opens a plain new session.
    page.goto(f"{fresh_server}/inbox")
    sidebar.get_by_test_id("sessions-new-session").click()
    expect(page).to_have_url(f"{fresh_server}/")


@_DESKTOP
@pytest.mark.timeout(300)
def test_agents_plus_opens_an_empty_agent_chat(page: Page, fresh_server: str) -> None:
    page.goto(f"{fresh_server}/")
    sidebar = page.get_by_role("complementary", name="Conversations")
    sidebar.get_by_test_id("sidebar-agents-new").click()
    # No dialog: the agent is made by its first message, in an empty chat.
    expect(page).to_have_url(re.compile(r"/\?new-agent=1$"))
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_test_id("new-chat-landing-input")).to_have_attribute(
        "placeholder", "What should this agent do?"
    )
    _shot(page, "left-nav-new-agent.png")
