"""Hovering an agent in the left nav opens the agent card.

Real server with a runner, built web app. The agent is made by its first message, so its
card has no thread details yet; the detail rows are covered by vitest.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests._helpers.host import isolated_host

_DESKTOP = {"width": 1280, "height": 800}
_MESSAGE = "Watch Omnigent PagerDuty alerts and investigate each one"


def _agent_ids(live_server: str) -> set[str]:
    response = httpx.get(f"{live_server}/v1/omni-agents", timeout=20)
    response.raise_for_status()
    return {agent["id"] for agent in response.json()["data"]}


@pytest.fixture
def online_host(live_server: str, mock_llm_server_url: str, tmp_path: Path) -> Iterator[str]:
    """An ``omnigent host`` daemon on the mock LLM; yields its host id once online."""
    with (
        httpx.Client(base_url=live_server) as client,
        isolated_host(
            tmp_path / "host",
            live_server,
            env={
                "OPENAI_BASE_URL": f"{mock_llm_server_url}/v1",
                "OPENAI_API_KEY": "mock-key",
            },
        ) as host,
    ):
        host.wait_online(client, timeout=90, poll_interval=1)
        yield host.host_id


def _screenshot(page: Page, name: str) -> None:
    folder = os.environ.get("OMNIGENT_E2E_SCREENSHOT_DIR")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(folder) / f"{name}.png"))


@pytest.mark.sidebar_product_default
def test_nav_row_hover_opens_the_agent_card(
    page: Page, live_server: str, online_host: str
) -> None:
    before = _agent_ids(live_server)
    page.set_viewport_size(_DESKTOP)
    page.goto(f"{live_server}/inbox")
    page.get_by_test_id("sidebar-agents-new").click()
    expect(page.get_by_test_id("agent-landing")).to_be_visible()
    page.get_by_test_id("new-chat-landing-input").fill(_MESSAGE)
    page.get_by_test_id("new-chat-landing-submit").click()
    expect(page).to_have_url(re.compile(r"/c/[^/?]+$"), timeout=60_000)
    created = _agent_ids(live_server) - before
    assert len(created) == 1, created
    (agent_id,) = created
    page.goto(f"{live_server}/inbox")
    row = page.get_by_test_id("sidebar-agents").get_by_test_id(f"sidebar-agent-{agent_id}")
    expect(row).to_be_visible(timeout=30_000)

    row.hover()

    card = page.get_by_test_id(f"sidebar-agent-{agent_id}-entry")
    expect(card).to_be_visible(timeout=10_000)
    expect(card.get_by_test_id("agent-card-status")).to_be_visible()
    expect(card.get_by_test_id("agent-card-owner")).to_have_count(0)
    _screenshot(page, "agent-card-nav-desktop")
